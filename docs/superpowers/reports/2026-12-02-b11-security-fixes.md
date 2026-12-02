# B11 五项安全修复：本地验证报告

日期：2026-12-02（Asia/Shanghai）。范围：用户指定的五项发现；在现有 feature/tivoo-autonomous-workflows 分支上保留并补齐已有未提交修复。未提交、推送、部署或连接 NAS/provider；未进行音频测试或 HA 实体动作。历史资格文件未修改。

## 修复结果

| 项目 | 当前实现与验证边界 |
| --- | --- |
| 本机 POST 控制面 | 所有 POST 在读取 body 前校验可信 transport Bearer 凭据。每次服务启动生成凭据，仅存放于 supervisor 私有的 `/run/workflow-builder/control-token`（目录 0700、文件 0600）；拒绝链接和特殊文件，不进入 task env/argv。缺省 create_server 凭据也不会开放匿名访问。可信 transport 拥有跨 task 管理权限；task 不持有此凭据。 |
| workspace 文件边界 | materialize 与文件访问使用固定目录描述符和 O_NOFOLLOW；读取/写入目标拒绝非普通文件、多硬链接及生产模式下外来所有者。写入使用新文件和目录内原子替换，不原地修改 task 可链接的 inode。已有目录不再被无条件 chown。UID 分配互斥且过期后保留映射。 |
| 输出容量 | selector 增量读取 stdout/stderr，每流仅保存 output_limit 原始字节，额外输出排空后丢弃并标记 truncated；不存在先完整 communicate 再截断。 |
| 超时和脱离后代 | 生产启动要求 root supervisor，执行降权到独立 task UID；串行执行并在每次命令收尾清理进程组及该 UID 的非僵尸进程。命令 deadline 覆盖输出读取/主进程等待；后代扫描清理最多 1 秒，主进程回收最多另 1 秒。清理失败仍回收主进程并关闭 pipe，返回执行错误，不报告成功。测试模式关闭 UID 隔离时不承诺生产级后代清理。 |
| provider 当前绑定 | 资格必须匹配当前 provider_model/provider_endpoint 指纹；当前绑定缺失、部分缺失或记录不匹配时 verified/degraded 降为 unverified。Compose 显式注入非秘密 model/endpoint 指纹字段；未配置时默认空并失败关闭。未提升任何资格记录。 |

部署接线：未来可信 transport 必须通过受保护通道获取启动时生成的控制凭据并添加 Authorization；当前 HA client 是 transport-neutral 接口，B12/B13 接线仍未实现。provider 当前绑定须来自可信运行配置，不能从旧资格记录倒推填充。两项 Compose 配置名分别是 `WORKFLOW_BUILDER_PROVIDER_MODEL` 和 `WORKFLOW_BUILDER_PROVIDER_ENDPOINT_FINGERPRINT`；后者应与记录中对实际 endpoint 采用的指纹格式一致，不包含 credential。

## 本轮实际验证

- Builder（Python 3.14）：**43 passed、7 skipped**；7 项需要 root/UID 映射，不在普通用户运行中冒充通过。
- Linux user/PID/mount namespace 内运行真实 UID 隔离测试（Python 3.14）：**7 passed**。覆盖脱离后代、关闭输出、父进程正常退出/超时、nondumpable、清理失败回收、目录链接不改变所有者、外来文件不被读取/接管。
- Python 3.11：Builder 普通用户 **43 passed、5 skipped**（当时尚未增加最后两项 root 文件所有权测试）；最终全部 **7 项** root/UID 测试另行在本地 namespace 中 **7 passed**。复用现有 pytest/PyYAML 的纯 Python 包，没有安装新依赖。
- HA Builder client + qualification：**13 passed、5 warnings**（依赖弃用警告）。因此当前本地针对性验证覆盖 **63 个不同用例**。
- 原始仓库全量 `scripts/test-ha.sh -q`：**1563 passed、2 failed、315 warnings**，没有将该结果描述为全绿。
- 两项失败为 `test_workflow_scheduler.py::test_interval_recovery_only_latest_once_across_restart[0-missed]` 和 `[120-verified_success]`，与既有 B10/B11 报告记录一致。使用既有报告的仅限该用例、`2026-12-01T12:00:00+00:00` 时钟 fixture，复跑 **2 passed、5 warnings**；未修改 Scheduler 生产代码、测试文件或系统时间。
- Ruff check、format check（8 个 Python 文件）、Python 3.11 compileall、git diff --check 通过。
- Superpowers requesting-code-review 独立只读审查：无 Critical/Important/Minor 发现；审查者独立运行 **43 passed、7 skipped**，没有独立重复 root namespace 测试。

TDD 补齐过程实际观察到硬链接读取泄漏、校验后新增硬链接导致原地写影响外部 inode、清理错误跳过主进程回收的 RED；对应修复后 GREEN。此前未提交的鉴权/输出/provider 基础实现被保留，本报告不声称这些既有实现的 RED 是本轮编写。

验证命令及完整本地日志保留于 git-ignored `.superpowers/sdd/b11-security-fixes/`。普通 pytest 自动加载插件时存在 HA/httpx2 alias 冲突；HA 使用仓库 `scripts/test-ha.sh`，独立 Builder 使用 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，没有修改依赖来掩盖该环境问题。

## 未验证事项

没有 NAS 镜像构建/部署、资源探测、生产 UID/timeout/HTTP 重验或实际 provider 资格请求。新代码对应的工具/skill 镜像指纹需要重新实测；旧资格不能自动沿用。NAS ready 与 provider 生产资格均不由本地测试证明。
