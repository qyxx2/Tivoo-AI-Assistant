# 计划索引

## 当前活动计划

- [2026-12-02-tivoo-ha-native-workflow-implementation-plan.md](2026-12-02-tivoo-ha-native-workflow-implementation-plan.md)：`feature/tivoo-autonomous-workflows` 当前 B0–B5 主计划。继续该分支的新会话应先读取 [HA-Native Workflow 设计](../specs/2026-12-02-tivoo-ha-native-workflow-design.md)、[合同矩阵](../specs/2026-12-02-tivoo-ha-native-workflow-contract-matrix.md)、本计划，以及 [旧路线归档交接](../reports/2026-12-02-autonomous-workflow-redesign-archive.md)。新路线先真实资格 HA-MCP + OpenAI Agents SDK + OpenAI-compatible provider，再接入 Tivoo；原 B12–B21 不再执行。

## 历史计划归档

> 除上方明确列出的当前活动计划外，本目录已完成计划和旧架构计划均归档；验收 GAP 仍保留在对应报告中，不因归档自动变为通过。

阅读规则：

- [x] 表示已有后续实现/测试/报告/部署证据确认完成。
- [ ] 表示历史上未执行、未完整核销或后来被新架构替代。
- 未勾选项不代表当前 backlog，也不要求为了形式完整主动复现。
- 实际使用出现问题时，从当前稳定基线建立专用分支和新计划，不恢复执行这些旧计划。
- 当前架构入口见 [docs/README.md](../../README.md)。

## 归档索引

### Autonomous Workflow 旧平台路线

- [2026-11-30-tivoo-autonomous-workflow-implementation-plan.md](2026-11-30-tivoo-autonomous-workflow-implementation-plan.md)：**2026-12-02 已归档/被 HA-native 路线取代**。B0–B11.1 有实现与资格证据；B12–B21 未执行且不再构成 backlog。归档原因和复用映射见 [重设计交接](../reports/2026-12-02-autonomous-workflow-redesign-archive.md)。

### Tivoo Control Center

- [2026-11-26-tivoo-control-center-implementation-plan.md](2026-11-26-tivoo-control-center-implementation-plan.md)：B1–B10 已收尾；[验收报告](../reports/2026-11-26-tivoo-control-center-acceptance.md)记录专项通过、全量既有失败及 UI smoke GAP。

### AstrBot / MCP

- 2026-11-09-p3-astrbot-conversation-agent-implementation-plan.md
- 2026-11-09-p3-astrbot-conversation-agent-batch-execution-plan.md
- 2026-11-09-p4-ha-mcp-tool-implementation-plan.md
- 2026-11-09-p4-ha-mcp-tool-batch-execution-plan.md

### Sherpa Wyoming / P7A

- 2026-11-10-p7a-sherpa-wyoming-implementation-plan.md
- 2026-11-10-p7a-sherpa-wyoming-batch-execution-plan.md

### P5 / P6

- 2026-11-11-p5b0-esp-idf-environment-compatibility-implementation-plan.md
- 2026-11-11-p5b1-esp32-station-ha-config-entry-implementation-plan.md
- 2026-11-11-p5b2-tcp-7778-diagnostics-implementation-plan.md
- 2026-11-11-p5b3-tcp-7777-spp-bond-implementation-plan.md
- 2026-11-11-p5b4-final-integration-acceptance-implementation-plan.md
- 2026-11-12-p6-esp32-ha-bidirectional-implementation-plan.md
- 2026-11-12-p6-esp32-ha-bidirectional-batch-execution-plan.md

### P6.5 / P6.6 / P6.7

- 2026-11-13-p6-5b1-normal-completion-control-group.md
- 2026-11-13-p6-5b2-pre-tts-cancellation-implementation-plan.md
- 2026-11-13-p6-5b3-tts-proxy-active-cancellation-implementation-plan.md
- 2026-11-13-p6-5b4-http-consumer-disconnect-implementation-plan.md
- 2026-11-13-p6-5b5-cancellation-module-boundary-decision-plan.md
- 2026-11-13-p6-5-batch-execution-plan-from-b6.md
- 2026-11-14-p6-6-tivoo-expression-state-machine-batch-execution-plan.md
- 2026-11-16-p6-7-ready-prompt-sound-batch-execution-plan.md
- 2026-11-17-conditional-followup-fix-plan.md
- 2026-11-17-phase-specific-prompt-assets-plan.md

### P6.8

- 2026-11-18-p6-8-s3-local-wake-roadmap.md
- 2026-11-18-p6-8-b1-b10-execution-plan.md
- 2026-11-19-p6-8-review-repair-execution-plan.md
- 2026-11-22-p6-8-qwen-realtime-migration-plan.md
- 2026-11-22-p6-8-b8-5-bridge-addendum.md
- 2026-11-23-p68-onset-timing.md
- 2026-11-24-p68-far-field-command-sensitivity.md
- 2026-11-25-p6-8-b8-8-stt-local-intent-qwen-text-plan.md
- 2026-11-25-p68-streaming-improvement.md

本索引只帮助定位历史；若目录新增新的活动计划，应在其完成后再移入这里的归档语义。
