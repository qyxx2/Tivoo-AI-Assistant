# B11 Security Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 完成用户指定的五项 B11 安全修复，不宣称 NAS 或 provider 重新资格已通过。

**Architecture:** 延续当前分支的未提交修复：独立可信 transport Bearer 凭据、dirfd/O_NOFOLLOW 文件访问、流式有界输出、独立 task UID 清理和 provider 当前绑定校验。补齐硬链接读取、原子替换写入、进程身份识别与有界清理、部署非秘密 provider 配置。

**Tech Stack:** Python 3.11+、Linux UID/process isolation、pytest、Docker Compose。

**Spec:** 用户本轮与上一轮五项发现及验收标准；仓库原设计 §9.5–9.7。

## Global Constraints

- 用户明确要求直接修复；在现有 feature 分支保留全部已有未提交工作，直接执行，不增设设计审批。
- 不操作 NAS、不部署、不更新历史资格证据、不调用 provider、不触发 HA 实体或音频。
- 独立内部控制凭据只授予可信 transport，不能交给 task；B12/B13 transport 尚未接线。
- 无当前绑定或资格指纹不匹配时保持 unverified。

## Review Focus

- 未认证和错误凭据的每个 POST 均无副作用，授权调用可用。
- 符号链接、硬链接及访问时路径替换不修改或泄露外部文件。
- stdout/stderr 同时输出、精确上限、超限和闭管后未退出均受限制。
- setsid/关闭输出/nondumpable 后代也必须清除，清理失败不能跳过主进程回收和关管。
- provider 缺失、部分绑定、变更、匹配及 degraded 记录均正确降级或保留。

### Task 1: Control plane
**Files:** server.py、test_http_security.py。
**Interface:** create_server(..., control_token=...)；所有 POST 校验同一可信 transport 凭据。
- [x] 验证已有未认证拒绝和授权调用；新增错误凭据、凭据文件权限/特殊文件回归，先 RED 再修复 GREEN。

### Task 2: Filesystem
**Files:** workspace.py、test_workspace.py。
**Interface:** WorkspaceManager read_text/write_text/materialize 保持签名。
- [x] 先写硬链接读取、写入期间新增链接/路径替换等回归并确认 RED。
- [x] 读取检查普通文件和链接数/所有者；新文件在 pinned parent 内写入并原子替换，避免修改外部 inode。
- [x] 复跑 workspace 全套。

### Task 3: Execution
**Files:** tools.py、新增 test_process_isolation.py、test_tools.py。
**Interface:** _run 保留原返回结构；生产独立 task UID，在 Linux namespace 中进行实际进程隔离测试。
- [x] 新增 detached/nondumpable 后代存活回归并观察 RED。
- [x] 实测核对 /proc 目录 UID 识别任务进程；清理异常仍回收主进程、关闭两条 pipe；清理时间有界。
- [x] 验证流式内存、双流和超时；非 root 测试跳过真实 UID 场景，另在本地 user/PID namespace 执行。

### Task 4: Provider binding
**Files:** server.py、test_tools.py、deploy/nas/compose/workflow-builder.yml。
**Interface:** provider_fingerprint={provider_model, provider_endpoint} 来自当前运行配置；endpoint 是非秘密指纹。
- [x] 覆盖无/部分/匹配/变更指纹以及 verified/degraded，不提升任何记录。
- [x] Compose 显式传递两项非秘密当前绑定配置，未配置默认空、资格失败关闭。

### Task 5: Verification and review
- [x] Builder、HA client/qualification、仓库测试脚本、Python 3.11、Ruff、compile、diff check。
- [x] 使用 requesting-code-review 派发独立只读 reviewer；处理重要发现。
- [x] 记录实际结果、跳过或失败原因与 NAS 未验证边界，不改写历史证据。
