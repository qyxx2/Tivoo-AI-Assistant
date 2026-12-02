# Autonomous Workflow B11 Builder Qualification

> **B11.1 更正（2026-12-02）：** 本报告保留 B11 当时的历史验收记录，但其中“live Manifest `ready=true` / skills 11 verified / tools 10/10 即足以代表完整 Builder ready”的结论已被 B11.1 实机复核推翻。当前权威结论见 [B11.1 qualification correction](2026-12-02-autonomous-workflow-b11-1-qualification-correction.md)：Manifest 固定覆盖 22 个 canonical tools，当前 10 verified + 12 unavailable/planned_b12，skills 4 verified + 10 unverified + 1 unavailable，最终 live `ready=false`。B11 的 workspace/security/provider 基础事实仍有效，资源数值与 image digest 已由 B11.1 新实测快照替换。

- 日期：2026-12-02（Asia/Shanghai）。
- 分支：`feature/tivoo-autonomous-workflows`；基线：`f638650`（B10）。
- 范围：仅 B11。建立 Workflow Builder service / task workspace、完成 tool / skill / provider / resource / network 真实资格并生成 Builder Manifest；没有进入 B12 Broker，也没有让 Deep Reasoner 创建或发布正式 workflow。
- 实机：NAS `192.168.3.94`；全程无有声测试、无 HA 实体动作。

## 实现

`services/workflow_builder/` 提供独立 Builder HTTP service。Workspace 以 `/workspace/<task_session_id>/` 为根，拒绝绝对路径、`..`、symlink escape，并在 root 容器内为每个 task 分配独立 UID；`workspace_exec` 子进程降权到该 UID，从而阻止生成代码直接读取别的 task workspace。terminal workspace 在 committed/discarded/failed 后保留 24h，之后惰性清理；缺失 workspace 可从 Draft refs 重新 materialize。

Builder Tool 只暴露 `workspace_read/write/patch/exec/test/git_status/git_diff/git_commit` 与 `skill_list/read`。`workspace_exec` V1 只允许 `python_file` / `python_compile`；test 固定使用容器内 pytest；子进程有 timeout、输出上限、最小环境变量且没有普通 host path。`/skills`、`/templates`、`/qualification` 只读，`/workspace` 可写；没有 Docker socket、没有 HA `/config`、没有 provider/business secret env。

HA 侧新增 transport-neutral `WorkflowBuilderClient` 和 `builder_manifest_ready()`；`qualification_records_from_builder_manifest()` 只转换资格记录，不把 unverified/unavailable 自动提升。

## 真实 NAS Builder 资格

- Docker `20.10.3`，docker-compose `1.28.5`。
- image digest：`sha256:5a0a13695c266571799eafc94b9023b4b3ed1e4ae3ea6e7cb940ddc9db4aacfb`。最终源码同步并重建后，对新 digest 重新完成 tool/skill qualification。
- container：`tivoo-workflow-builder_workflow-builder_1`，最终 `running / healthy`。
- memory hard limit：`512 MiB`；CPU 使用 `cpu_shares=512`，当前 DSM/Docker 无可证明的 CPU hard limit。
- 最终 digest 实测 idle memory `29.1 MiB`；32 MiB allocation + pytest CPU probe 峰值 `100.6 MiB`、`100.00%` 单核 CPU；`docker top` 实测进程峰值 3，probe returncode 0。
- Synology Docker 的 `docker stats` PIDs 字段在本环境恒为 0；同时 `docker-compose config` 虽接受 `pids_limit`，实际创建容器的 `HostConfig.PidsLimit` 仍为空。因此最终 Manifest 明确记录 `pids_limit_supported=false`、`pids_limit=null`，以真实进程峰值 3 作为观测事实，不把语法接受误报为运行时限制。
- 独立 internal bridge `172.25.0.0/24`，Builder IP `172.25.0.2`，无 published host port；实际公网 socket probe 失败。
- mount 事实：`/workspace rw`；`/skills ro`；`/templates ro`；`/qualification ro`。secret env name scan 为 0。

实机通过 Builder 自己的 HTTP/tool path 复核 10 个工具；跨 task 绝对文件读取由独立 UID 拒绝，`../` traversal 被 API 拒绝，非 allowlist `shell` exec 被拒绝。证据快照位于 `docs/superpowers/reports/evidence/autonomous-workflow-b11/`。

## Skill Qualification

NAS `/skills` 使用固定 Superpowers `7.0.1` 副本。实际 `skill_list` / `skill_read` loader 可读；随后使用 Builder 真实 workspace 完成最小 RED→GREEN→compile→git commit 流程：

1. 缺少 `src.calc` 时 `workspace_test` 返回 2（RED）。
2. 通过 `workspace_write` 增加最小实现后测试返回 0（GREEN）。
3. `python_compile` 与 `workspace_git_commit` 成功（verification / executing-plan 基线）。

最终 skill records：11 verified、3 unverified、1 unavailable。`diagnosing-superpowers`、`dispatching-parallel-agents`、`subagent-driven-development` 未在 B11 资格范围内，保持 unverified。`requesting-code-review` 虽 loader 可读，但该 skill 明确要求 reviewer subagent dispatch，而当前 Builder/Reasoner 工具面不存在该 capability，因此记录 `unavailable`，不能因为文件存在就标 verified。`using-superpowers` loader + simulation 为 verified，满足 Builder ready gate。

## Provider Qualification

B11 没有把 provider credential 放进 Builder。Post-B0 已对 DashScope OpenAI-compatible `/chat/completions` + `qwen3.8-flash` 完成真实 function tool calling 与 strict `json_schema` HTTP 200 资格；本批重新核对当前 NAS 配置：

- endpoint 与 Post-B0 精确 endpoint 一致；
- model 仍为 `qwen3.8-flash`；
- qwen config env 仍存在所需三个命名项，文件权限 `0600`；
- Compose `1.28.5 --env-file` 的选择性三值映射语义用 dummy env 重新验证通过；
- Builder 容器没有任何 provider secret env。

因此 `chat_completions` / `function_tools` / `strict_json_schema` 继续为 verified。`runtime_binding` 为 degraded：选择性注入路径和同一 exact provider 组合已资格，但持久 Reasoning Gateway 接线属于 B13，不在 B11 越批实现。若未来 model/endpoint 变化，必须对精确组合重跑资格。

## Builder Manifest

最终 live Manifest：`ready=true`；tools 10 usable / 10；skills 11 verified；provider 的 chat/function/strict 为 verified、runtime binding 为 degraded；image/resource/network/mount 事实均来自上述真实 NAS 环境。Manifest 会比较 tool/skill record 的 `environment_fingerprint` 与当前 image/Superpowers；指纹不匹配时，即使旧记录曾是 verified/degraded，也立即降为 unverified，防止旧镜像资格漂移。`builder-manifest.json` 是本批最终快照，`tools.json`、`skills.json`、`provider.json` 保存实际资格输入。未资格记录没有进入 verified/degraded。

## 裁决与边界

1. `pids_limit` 以实际 Docker HostConfig 为准，而不是以 Compose schema 接受为准；因此最终记录 unsupported。
2. `requesting-code-review` 以其真实依赖为准，没有 subagent dispatch 就不能标 usable。B11 最终审查采用执行者 read-only 自审，不伪造独立 reviewer。
3. provider exact model/endpoint 未变化，沿用 Post-B0 的真实 API 功能资格；本批只复核绑定事实和选择性映射，不重复接触/暴露 API key。
4. Builder internal network 不等同 Runner 网络；Builder shell/pytest/git 不能进入 Workflow IR，生产 Runner 仍由后续批次负责。
5. B11 不实现 B12 Broker、B13 Deep Reasoning Gateway、正式 workflow mutation/publish。

## 验证

- B11 focused：`tests/services/workflow_builder` + Builder client + qualification，共 **22 passed / 5 warnings**。
- AW-C186 stale-fingerprint 测试按 TDD 先确认 RED（旧实现对 changed digest 仍 `ready=true`），修正后 GREEN；已包含在上述 22 passed。
- workflow 回归 raw run：**402 passed / 2 failed**；仅失败 B8 已知 `test_interval_recovery_only_latest_once_across_restart` 两个参数化用例，原因与 B10 报告一致，为固定日期 fixture 与真实时钟竞争。本批没有修改 Scheduler。
- 对上述两项使用 B10 已记录的限定时钟 fixture，并同时重跑 B11 focused 子集：**24 passed / 5 warnings**。
- Ruff：B11 新增/修改 Python 全绿；`qualification.py` 只忽略 HEAD 已存在的 `TRY004`，其 import lint 已修；Ruff format check 与 compileall 通过。
- 最终 NAS：生产容器运行最终 digest `sha256:5a0a13695c266571799eafc94b9023b4b3ed1e4ae3ea6e7cb940ddc9db4aacfb`，live healthcheck 通过，Manifest `ready=true`。
- 全程没有有声测试、没有触发 HA 实体动作。
