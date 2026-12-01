# Autonomous Workflow B5 HA Script Compiler / Leaf Bridge

- 日期：2026-12-01（Asia/Shanghai）
- 分支：`feature/tivoo-autonomous-workflows`
- 基线：`c4cc615`（B4）
- 范围：仅 B5。实现 Compiler、内部 Leaf Bridge，并在全局 Runtime 暴露 Compiler；Registry mutation 和生产 run admission 仍保持关闭，Run Journal / Runner / Scheduler 由 B6–B8 实现。

## 编译与运行边界

- `WorkflowScriptCompiler.compile(definition, bindings, executor_manifest)` 消费重建后的 immutable definition 和精确相同的 CapabilityBinding snapshot。返回 HA sequence、真实 action path 的 step mapping、leaf response mapping、instrumentation plan 和 SHA-256 definition hash。hash 覆盖 definition/bindings、使用的 executor qualification/version/policy 和编译器版本/sequence，不调用 LLM、不写 Registry、不执行服务。
- `async_validate(compiled)` 按 B0 已实测的 `cv.SCRIPT_SCHEMA → async_validate_actions_config` 路径验证产物。同步 `compile` 本身不等于 ready/admission；未来消费者必须同时通过 B4 实时依赖检查及本方法，运行前仍要重新核对 binding/schema/qualification。
- condition / choose / delay / wait_template / wait_state / count、for_each、while、until repeat / parallel / variables / return 全部生成原生 HA Script。wait_state 比较当前 state/attribute，因此已满足目标时可立即继续，不依赖未来变化事件；timeout/continue_on_timeout 交 HA。Python 只递归编译静态树及定位 identity，没有运行 choose/repeat/wait 的解释器。
- delay/count/items 动态值只渲染一次，由 HA 原生 if 检查范围。guard 通过内部错误服务抛 `runtime_bound_exceeded`，不截断超限值。HA 原生 `stop(error=true)` 的 abort 在顶层转成返回，不能作为可靠异常。for_each 的合法有界 sequence 归一为 list；while 前置上限，until 在 body 前将原生 index 保存进系统保留变量，用户覆盖 `repeat` 不会绕过上限。
- `ha_service` 使用 pinned service/target 稳定 ID 和原生调用；渲染后的 schema 校验、错误传播交 HA，不绕过 B4 对静态参数的校验。拒绝把原始 target selector 塞入 data，也拒绝将两个内部 bridge service 当普通服务 binding 执行。
- `WorkflowScriptBridge` 使用 B0 **HA-SCRIPT-08** 已验证的 service `response_variable` 回传结构化 leaf response；**HA-SCRIPT-09** 的显式 instrumentation service 提供稳定 step identity。step ID 先编码为 opaque string，避免 Jinja 或数字解析改变身份；owner token 带非数字前缀。服务调用必须同时匹配 active owner token、HA Context 和 pinned definition 中的 step。
- B1 的 announce 本身没有 `result_var` 字段；不为它扩展 IR 或伪造播放结果。只有已有合法 result_var 的 leaf 才生成 response mapping。
- owner scope 的注册/撤销与 Script lifetime 分离，由未来 Runner 管理。无 owner、已 retire、Context 不同、未知 step、非 leaf 调用均关闭。B5 的 Runtime 只提供 compiler，不注册可执行服务、不创建 owner。Bridge 服务只在显式测试/未来 owning Runner 接线时注册。
- Leaf executor 目前只实际实现 `read_state`，输出 `{value: ...}`。connector/code_asset/subworkflow/announce 仅提供可信 handler 注入接口；资格缺失或 handler 不存在均不返回伪造结果。外部 handler 的 structured response 测试只使用明确的测试 qualification，不提升 canonical manifest 中的真实资格。
- instrumentation plan 只描述采集位置，未创建第二份 Run Journal。start/end 只是控制流边界，不等于业务成功或设备 postcondition；condition false / return / failure / cancel 的整体终态及 parallel 分支汇总由 B7 Runner 负责。

## 明确收缩的 V1 能力

以下情况返回 `qualification_unavailable`，不得被未来消费者解释为 ready：

1. `continue_on_error=true`：B0 尚未证明忽略异常后仍能区分真实失败事实；直接套用 HA 参数会把失败与普通 end hook 混淆。当前拒绝所有类型的该选项，不静默丢弃，也不写异常控制流解释器。
2. `ha_service.timeout_seconds`，以及非叶子/非 wait 节点额外提供的 timeout：当前映射没有已资格的通用 action coroutine timeout，不能静默省略。wait timeout 和内部 leaf timeout 则实际保留。
3. response-only HA service：当前 CapabilityBinding snapshot 只有 schema hash，没有可编译的 response mode。`async_validate` 用当前 HA service registry 检测并拒绝缺少 response variable 的 ONLY 服务，不让有效 action schema 掩盖确定的运行失败。没有扩展绑定 ABI 或伪造 service output。
4. canonical manifest 未资格的外部 executor、Announcement owner 等能力继续不可用；B5 未引入 connector/code/announcement 生产实现。

这些限制是 AW-C043/C100/C101 所要求的关闭行为，后续若要开放须由 owning executor 补充资格和可观测的结果机制。

## TDD、复核与验证

- 基线：global runtime + validation 40 passed / 11 既有 warnings。
- RED：compiler 缺失时 collection failure；后续 mapping/空 attribute 以及复核问题各有复现。独立复核前 B5 29 passed，首轮完整 HA 回归 1343 passed / 314 既有 warnings（214.67 秒）。
- 独立只读复核：1 Critical、6 Important、1 Minor。Critical 为 until 上限受用户 repeat 变量覆盖；Important 包括错误继续执行的事实缺失、identity 被模板解析、内部服务绕行、response-only、tuple/list 与生成语义资格/timeout。13 个复核回归均见到 RED，再一轮修复到 GREEN。补充真实原生服务 payload 渲染/校验与 wait_state 的选择性资格丢失测试。
- 最终 B5 聚焦：44 passed / 5 既有 dependency warnings，3.09 秒。
- 最终完整 HA 回归：`./scripts/test-ha.sh -q`，1358 passed / 314 既有 warnings，208.91 秒，无失败。
- Ruff、workflows compileall、git diff --check：通过。
- 延后 Minor：`CompiledWorkflow` frozen record 内部 sequence/mapping 仍是可变容器。当前无生产 cache consumer；后续 cache/admission consumer 必须将其视为只读，不能修改后复用原 hash。深冻结/序列化 API 不在此次修复中加入。

## 真实 NAS 复测

- 使用仓库历史部署记录中的 `root@192.168.3.94` 和已有 SSH key，容器 `homeassistant` / HA **2026.11.0**。
- 只把三个模块和 probe bundle 复制到容器临时目录 `/tmp/tivoo-b5-c4cc615-20261201`，按 B0 做独立 in-process HA 实例、临时 config 和 `probe.b5` 状态；未复制到生产 `/config`、未重启生产 HA、未调用真实家庭服务/设备。
- **7 个样例 PASS**：read_state structured response + choose/count/wait/parallel；for_each；bounded while；bounded until；用户覆盖原生 repeat 时 until 仍遵守上限；wait cancel 无后续动作；超限 count 真实 error propagation。
- [原始结构化结果](evidence/autonomous-workflow-b5/nas-script-smoke.json) 保存 image ID、HA version、每个 sequence hash、事件/结果、compiler source SHA-256。已确认 NAS 的 compiler SHA-256 与最终本地 production file 相同。
- [复测脚本](evidence/autonomous-workflow-b5/probe.py) / [基础 definition fixture](evidence/autonomous-workflow-b5/definition.json) 可复核；复跑需在临时目录建立 `b5_workflows` 包，复制本提交的 compiler/catalog/models、canonical qualification manifest，以及 `scripts/probe-autonomous-workflow-baseline.py` 为 `baseline.py`。probe 不依赖 pytest 或生产认证信息。
- 已取回结构化证据并清理容器中本批独占的临时目录。
- 这证明当前 NAS 镜像内 B5 编译器与 bridge 的运行机制，**不代表**生产 workflow 服务已接线或完成 B7/B21 端到端部署验收。

B5 单独提交后停止，未进入 B6。
