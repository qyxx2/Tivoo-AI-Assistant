# Autonomous Workflow B11.1 Builder Qualification Correction

- 日期：2026-12-02（UTC+8）。
- 分支：`feature/tivoo-autonomous-workflows`；基线：`7e7faf8`（B11）。
- 范围：只修正 B11 的 Builder Manifest ready gate、canonical tool 完整性与 skill qualification 证据，不实现 B12 Broker、不调用 Deep Reasoner、不发布正式 workflow。
- 实机：NAS `192.168.3.94`。全程无有声测试、无 HA 实体动作。

## 为什么需要 B11.1

B11 的 Builder 容器、task workspace、隔离、资源与 provider 基础资格本身成立，但复核设计 §9.5/§9.7 和合同 AW-C183/AW-C196 后发现两项过度声明：

1. 原 `ready=true` 只强制 `workspace_read/write/test`、provider 和 `using-superpowers`，没有把 workflow/capability/HA/connector/docs discovery 与 `validation_run` 的必要资格纳入完整 Builder ready gate。
2. 原 skills 11 verified 主要建立在一次综合 RED→GREEN→compile→git commit 流程上，不能证明所有 11 个 skill 都分别完成了自身最小模拟任务。

B11.1 的目标不是提前实现 B12，而是让当前资格状态严格反映真实能力：缺什么就明确 unavailable/unverified，并保持 fail-closed。

## Manifest 与 ready gate 修正

`services/workflow_builder/server.py` 现在固定枚举合同 §24.1 的 22 个 canonical Builder Tool。Builder 容器当前直接实现并实测的 10 项继续保留真实 schema 和资格：

`workspace_read/write/patch/exec/test`、`workspace_git_status/diff/commit`、`skill_list/read`。

B12 才负责的 12 项现在也进入 Manifest，但明确记录为 `unavailable`、limitation=`planned_b12`，且不伪造 schema/evidence：

`workflow_search/get/runs`、`capability_search/get_schema`、`ha_entity_search/service_schema`、`connector_schema`、`credential_availability`、`docs_search/read`、`validation_run`。

服务端与 HA `builder_manifest_ready()` 使用同一 create/revise 最低门槛；必要 discovery/validation 任一未资格时都不能返回 ready。当前 live Manifest 因上述 B12 能力尚未实现而正确为 `ready=false`。这表示“完整 Deep Reasoner Builder 尚未 ready”，不是 Builder 容器故障。

## Skill Qualification 更正

重新按 AW-C196 审计 B11 的真实证据后，只保留能由当时实际 loader + 综合模拟直接支持的 4 项 verified：

- `using-superpowers`
- `test-driven-development`
- `executing-plans`
- `verification-before-completion`

原先没有独立最小模拟证据的 `brainstorming`、`finishing-a-development-branch`、`receiving-code-review`、`systematic-debugging`、`using-git-worktrees`、`writing-plans`、`writing-skills` 降为 unverified；原本的 `diagnosing-superpowers`、`dispatching-parallel-agents`、`subagent-driven-development` 继续 unverified。`requesting-code-review` 继续 unavailable，因为当前 Builder/Reasoner 没有其要求的 reviewer subagent dispatch。

最终 skill 状态：**4 verified / 10 unverified / 1 unavailable**。没有为了满足设计名称而伪造资格。

## TDD 与测试时钟修正

B11.1 先用测试证明两个旧行为确实错误：

- 仅旧三项 workspace 工具已资格时，旧服务端仍返回 `ready=true`；RED。
- `validation_run=unavailable` 时，旧 HA ready helper 仍返回 true；RED。

最小实现后两项 GREEN。

workflow 全回归第一次出现 3 个额外 `WorkflowCommandService` 失败。系统化排查确认这些测试把 receipt 时间固定在 2026-12-01，但重建服务时没有继续注入 fixture clock，到了 2026-12-02 后真实时钟使 24h receipt TTL 正常过期。三个用例独立复现 3/3 失败。修正仅让测试重建的服务继续使用同一 fixture clock，不改变生产 TTL、Registry 或 CommandService 行为；修正后 3/3 GREEN。

## 真实 NAS 最终资格

最终镜像：

`sha256:893fe02672c27ad4abfea67da8cb7b5fddf55bbe280d412c5bdd41560674351a`

生产容器 `tivoo-workflow-builder_workflow-builder_1` 最终为 `running / healthy`。本地与 NAS 的 `server.py`、`tools.py`、`workspace.py`、Dockerfile、requirements、compose 源码 hash 一致。

新 digest 重新执行资源探针，而不是沿用 B11 旧镜像数字：

- idle memory：**29.83 MiB**
- 32 MiB allocation + CPU probe peak memory：**78.46 MiB**
- peak CPU：**97.58%**
- `docker top` process peak：**3**
- probe returncode：**0**
- memory hard limit：512 MiB
- CPU：`cpu_shares=512`；当前 DSM Docker 仍无可证明 hard CPU limit
- PIDs hard limit 仍 unsupported；`docker stats` PIDs 在本环境仍不可靠

网络/隔离复核：

- Docker internal network：true，`172.25.0.0/24`
- Builder IP：`172.25.0.2`
- published host ports：0
- 实际公网 socket probe 到 `1.1.1.1:443` 超时，确认 egress blocked
- `/workspace` rw；`/skills`、`/templates`、`/qualification` ro
- 无 Docker socket、无 HA `/config`
- Builder secret env name scan：0

最终 digest 上又重新通过 Builder 自身 HTTP/tool path 做了一次资格闭环：10 个直连工具全部实际调用；4 个保留 verified skill 全部重新 `skill_read`，并完成 RED(test returncode 2) → GREEN(0) → compile → git status/diff/commit。证据保存为 `evidence/autonomous-workflow-b11/b11-1-requalification.json`，qualification records 的 evidence refs 与 fingerprint 均指向该最终 digest；必要重启后 live Manifest 已读取到新证据。

最终 live Manifest：

- `ready=false`
- tools：**10 verified / 12 unavailable**
- skills：**4 verified / 10 unverified / 1 unavailable**
- providers：**3 verified / 1 degraded**
- provider runtime binding 仍 degraded，仅因为永久 Reasoning Gateway wiring 属于 B13

## 验证结果

- Builder service focused：**9 passed / 2 warnings**
- HA Builder client + qualification：**13 passed / 5 warnings**
- 3 个 CommandService clock-drift 用例：修正前独立 **3 failed**，修正后 **3 passed / 5 warnings**
- 最终 workflow regression：**393 passed / 2 failed / 12 warnings**。仅剩 B8/B10 已记录的 `test_interval_recovery_only_latest_once_across_restart` 两个参数化固定日期/真实时钟冲突；B11.1 未修改 Scheduler。
- 提交前新鲜 Builder service focused：**9 passed / 2 warnings**。
- 提交前新鲜 HA Builder client + qualification + WorkflowCommand focused：**57 passed / 5 warnings**。
- Ruff check：通过；Ruff format --check：5 个变更 Python 文件全部已格式化。
- compileall：`services/workflow_builder` + `homeassistant/custom_components/tivoo/workflows` 通过。
- `git diff --check`：通过；最终 staged secret value scan：**0 hits**。

## 边界与后续

B11.1 没有实现 Reasoning Tool Broker、Skill Resolver runtime、Deep Reasoning Gateway 或任何 Registry mutation。B12 必须真实接通并资格当前 `planned_b12` 的 canonical discovery/validation tools，更新 Builder qualification records；之后才允许完整 Builder 重新计算 `ready=true`。

B11 原报告保留作为历史记录，但其中 `ready=true`、`skills 11 verified`、`tools 10/10 即代表完整 Builder ready` 的结论被本报告取代。B11 的 workspace/security/provider 基础事实仍有效；当前 image/resource/Manifest 事实以 B11.1 evidence 快照为准。
