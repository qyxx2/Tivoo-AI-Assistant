# B11 Isolation Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修正 B11 复核发现的跨 task 控制面绕过、文件访问竞态和无界输出，不进入 B12/B13。

**Architecture:** Builder POST 仅允许持有独立内部控制凭据的 trusted transport；凭据只存在 root-only runtime file，不进入 env/argv/workspace/模型。文件操作使用 dirfd + O_NOFOLLOW，避免 root 服务代 task 跟随可变 symlink；命令流式收集有界输出并在固定 deadline 内收尾。

**Tech Stack:** Python 3.11 Builder、Python 3.14 HA tests、Docker Compose 1.28.5。

**Spec:** `docs/superpowers/specs/2026-11-30-tivoo-autonomous-workflow-design.md` §9.5–9.7；合同 AW-C183–C196。

## Global Constraints

- 在用户指定 feature/tivoo-autonomous-workflows 原分支修复；无 Registry mutation、HA 实体动作、音频测试。
- NAS 正在使用；只串行小型探针，不运行 CPU 压力测试，不并行构建。
- 新镜像不能沿用旧 tool/skill verified 指纹；没有重新实测的条目保持 unverified。
- 用户已授权发现明确缺口后直接修改；本计划直接执行，不另设审批停点。

## Review Focus

- task Python 调用 root HTTP API 指定其它 task；必须拒绝。
- materialize、read/write、chown 遇到可变 symlink/hardlink；不能触及其它 task 或 root 文件。
- 大量 stdout/stderr；服务收集内存有界。
- 后代进程保留 pipe/脱离进程组；请求不能超出 deadline 无限等待。
- UID 分配并发与 terminal 清理；不能把仍可能被旧进程持有的 UID 分给新 task。

### Task 1: Control plane authorization

**Files:** server.py、tests/services/workflow_builder/test_tools.py、新增 test_http_security.py。
**Interface:** create_server(..., *, control_token: str)；main 从 root-only `/run/workflow-builder/control-token` 读取/生成 token。健康检查和只读 Manifest 无需凭据；所有 POST 校验 Bearer。

- [ ] RED：运行真实 HTTP server，未认证的 task 跨读、写、materialize、terminal、cleanup 返回 401，合法 transport 仍成功。
- [ ] GREEN：实现鉴权、凭据文件严格权限检查，响应与普通 env 无凭据。

### Task 2: Task filesystem boundary

**Files:** workspace.py、test_workspace.py。
**Interface:** 保留 WorkspaceManager 公共接口；文件创建/打开/归属使用 pinned directory descriptors，拒绝 symlink 和多链接写入。

- [ ] RED：materialize 的 src symlink 不可 chown/写入其它 task；task root symlink 不可读；read/write leaf 与父目录竞态不可逃逸；hardlink write 不可修改 root-owned file。
- [ ] GREEN：实现安全目录遍历与 UID 分配互斥；不回收 UID 映射以避免旧进程身份复用。

### Task 3: Bounded execution

**Files:** tools.py、test_tools.py。
**Interface:** _run 返回原有 returncode/stdout/stderr/truncated，流式 drain 输出且只保存每流 output_limit bytes；deadline 包含 pipe 读取与进程收尾。

- [ ] RED：较大输出内存不会随总输出增长；脱离进程组继承 pipe 的后代不会无限阻塞。
- [ ] GREEN：selector + monotonic deadline；超时 kill/reap 主进程并关闭本端 pipe，无第二次无界 communicate。

### Task 4: Qualification and reporting

- [ ] 运行 Builder tests、HA client tests、HA 全套；记录所有失败，不改无关生产行为。
- [ ] Ruff、compileall、git diff --check。
- [ ] NAS 先读负载和现有服务，仅用小型隔离探针复验，不伪造新镜像资格。
- [ ] 在报告中记录旧结论失效范围、修复验证、未完成的部署/资格及 B12/B13 边界；更新主计划链接。
