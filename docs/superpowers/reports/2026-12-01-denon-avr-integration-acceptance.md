# Denon AVR / MPD Output Integration — B8 软件合同验收

**日期：** 2026-12-01（Asia/Singapore）
**分支：** `feature/denon-avr-integration`
**工作树：** `/home/Gold/WorkSpace/Tivoo-AI-Assistant-denon-avr-integration`
**范围：** 仅 B8；mock HA 软件合同验收、静态边界审计与必要的本分支回归修复。未部署 NAS/HA/Qwen，未发送真实 Denon/MPD/Tivoo 动作，未做任何有声测试。

## 1. 结论

**B8 SOFTWARE PASS。** B1～B7 的软件合同在 mock HA 环境闭环，静态边界未发现设计越界；允许后续按计划进入 B9 的真实 NAS/HA/Qwen/AVR 部署与最终验收。

B8 不把以下真实运行项提前记为 PASS：生产 Qwen frontend enabled/disabled surface、真实 Assist MCP `tools/list`、真实 AVR/MPD/Tivoo service 链、真实语音/显示、AutoPlay 实机 non-regression。这些全部保持 **B9 pending**。

B8 首轮 `mpd_server` 专项暴露 1 个本分支测试夹具回归：B4 新增 listening-volume route 后，既有 MPD acceptance 测试手工构造的 Tivoo entity 缺少生产实体必有的 `runtime`。该测试在进入原本“复杂 next 应 fallback Qwen”断言前抛出 `AttributeError`。修复仅给该 fixture 传入 `_loaded_runtime()` 已创建的真实 runtime；**无产品代码修改**。RED 为 1 failed / 145 passed，单测修复后 GREEN 为 1 passed，完整 MPD 专项最终 146 passed。

## 2. 软件测试门禁

| 门禁 | 命令/结果 | B8 |
|---|---|---|
| MPD-Server 全专项 | `./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server -q` | **PASS — 146 passed** |
| Tivoo 相关专项 | B8 计划列出的 9 个 Tivoo test modules | **PASS — 294 passed** |
| Qwen frontend cold-start | `node --test deploy/nas/qwen/tests/wait-ha-mcp.test.mjs` | **PASS — 3 passed** |
| Review Focus + Context/Control Center 定向复核 | listener/source-mode/cache/Qwen-failure/two-next/context/service-event | **PASS — 18 passed** |
| diff whitespace | `git diff --check` | **PASS** |

测试使用主仓库已有 Python venv，通过 `PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python` 运行；独立 worktree 本身没有重复创建 venv。pytest 输出中的 HA/aiohttp deprecation/NotAppKey warnings 为既有测试环境警告，本批没有新增对应运行时失败。

## 3. B8 静态边界审计

### 3.1 输出链与协议边界

**PASS**

- Denon 控制仍只经 HA 标准 `media_player` service。
- 相关生产代码未出现 Denon Telnet/HTTP/private socket 控制。
- 未新增 MPD 6600 client、`MPDClient` 或第二套 MPD authority。
- 未新增 receiver 周期 polling loop。
- 未给 AutoPlay 自然推进增加 receiver hook。
- `pause` / `seek` / MPD hardware volume 路径不调用 Playback Guard；定向测试通过。
- Qwen/Assist MCP 未新增 `prepare_receiver` Tool，也没有模型侧 Denon state machine。
- 当前分支变更未引用、未依赖 `feature/tivoo-autonomous-workflows`。

### 3.2 Context / Control Center

**PASS（mock/software）**

- Playback Guard 的 `turn_on` / `select_source` / `select_sound_mode` service 使用调用方原 `Context`。
- MPD play service 与 Guard 接收同一个调用 `Context`。
- listening-volume receiver/Tivoo service 使用同一个调用 `Context`。
- `test_service_event_and_actual_route_share_turn` 两个参数分支均通过，证明 Control Center 仍由真实 HA service event 与 route result 关联同一 turn。
- B1～B7 diff 没有修改 `control_center/` 的事实采集模型；新增 Qwen error display 只看已知 Tool identity + `status=failed`，不解析 MCP result/最终自然语言猜错误类型。

## 4. Review Focus 五项核销

| Review Focus | 证据 | B8 |
|---|---|---|
| listener race | `test_off_registers_listener_before_turn_on_and_cleans_up_on_success` | **PASS** — listener-first；service 内同步出现 on event 也不漏；终态 cleanup |
| source-old-mode DIRECT | `test_on_wrong_source_always_sets_source_then_direct_even_if_old_mode_is_direct` | **PASS** — source 改为 CBL/SAT 后仍显式再设 DIRECT |
| set_volume failure cache | `test_b4_set_volume_failure_keeps_previous_cache` | **PASS** — service 失败时 cache 保持旧值/unknown |
| unrelated Qwen Tool failed | `test_qwen_tool_failure_display_uses_tool_identity_and_status_only` | **PASS** — 无关 Tool、非 failed status、伪失败 result 文本均不触发 Denon/volume error display |
| two-next no dedupe | `test_two_consecutive_next_actions_execute_two_mpd_mutations` | **PASS** — prepare 可串行，两个 next mutation 均执行 |

## 5. 合同门禁核销

| 门禁 | B8 结果 |
|---|---|
| AUTHORITY | **PASS** — MPD-Server 仍是音乐权威；本分支未修改 MPD-Server 后端，也无第二 MPD client |
| READY-NOOP | **PASS（mock）** — ready 只读 state、零 Denon service，显式 mutation 保留 |
| SOURCE-MODE | **PASS（mock）** — wrong source 固定 source→DIRECT；source 正确时只补 mode |
| POWER-ON | **PASS（mock）** — listener-first、一次 turn_on、event wait、1.5 s 有限 timeout、全路径 cleanup、无 polling；真实时序来自 B0 |
| GUARD-COVERAGE | **PASS（mock）** — play_song/collection/random/next/previous/media_play 覆盖；pause/seek/hardware volume 不触发；AutoPlay 未新增 hook |
| PLAYING-RESUME | **PASS（mock）** —显式 media_play 在 MPD 已 PLAYING 时仍先 prepare，再允许 no-op |
| PREFLIGHT-NO-POWER | **PASS（mock）** — collection no_match / random no candidate 在 Guard 前返回 |
| VOLUME-AUTO | **PASS（mock）** — Denon on→receiver、off→Tivoo、unknown/unavailable→error |
| VOLUME-EXPLICIT | **PASS（mock）** — explicit receiver off 不开机；explicit Tivoo 不读 Denon |
| NATIVE-STEP | **PASS（mock + B0 fact）** — relative receiver 只调用 volume_up/down；B0 已验证真实 native step |
| TIVOO-CACHE | **PASS（mock）** — success 后更新；失败不更新；初始/reload unknown 不猜 |
| LOCAL-ROUTE | **PASS（mock）** — matcher 只提取确定性 volume intent；设备选择由 Router；local hit 不重复走 Qwen |
| MCP-SURFACE | **B8 software PASS / B9 pending** — 两个专用 Tool 已注册并有测试；生产 frontend enabled/三个 raw volume disabled 与真实 tools/list 留 B9 |
| MCP-ERROR | **PASS（mock）** — stable safe error 文本经 HA Tool error 边界保留；Qwen tool failure 可继续生成最终错误总结 |
| LOCAL-ERROR-TTS | **PASS（mock）** —明确业务失败走现有 TTS-only/TTS_PLAY；无安全文本时才使用既有 failure ACK |
| ERROR-DISPLAY | **PASS（mock）** — local structured failure 与 relevant Qwen failed Tool 触发 error；不解析 result；ERROR precedence/TTL 有测试 |
| CONTEXT | **PASS（mock）** — Denon prepare、MPD/volume mutation 与 Control Center 事件保持原 Context |
| TIMEOUT | **PASS for frozen software values / B9 runtime pending** — B0 冻结 power-on 1.5 s、playback MCP 12 s、listening-volume MCP 2 s；生产 frontend 应用与真实完整 Tool chain 留 B9 |
| CONCURRENCY | **PASS（mock）** — prepare lock 不合并用户 mutation；连续两个 next 均执行 |
| NON-REGRESSION | **PASS（software）/ B9 real smoke pending** —专项覆盖 Queue/MPD hardware volume/TTS/follow-up/Target Speaker/Control Center 相关软件面；真实 AutoPlay 与硬件链留 B9 |

## 6. 本批唯一修复

文件：

- `tests/homeassistant/custom_components/mpd_server/test_acceptance.py`

修改：

- 在 `test_tivoo_complex_conditional_next_is_unhandled_for_qwen_path` 的手工 Tivoo entity fixture 中加入 `runtime=_runtime`。

原因：

- B4 已使 `_async_route_local_transcript()` 在 music quick miss 后必经 listening-volume matcher；生产 `TivooAssistSatellite` 始终持有 runtime。
- 旧 B7 acceptance fixture 仍按 B4 前实体形状构造，因而属于测试夹具未同步，而不是生产对象允许缺 runtime。
- 使用 `_loaded_runtime()` 提供的真实 runtime，比加入空 mock 或绕过 volume route 更贴近生产合同。

没有为了 B8 修改产品实现、扩大功能、加入兼容分支或跳过新 volume route。

## 7. B9 pending

B8 **没有**执行以下动作，也不据此宣告通过：

- 部署本分支 HA custom components 到 NAS；
- 操作真实 Denon/MPD/Tivoo；
- 读取生产 Assist MCP `tools/list`；
- 修改生产 Qwen `frontend-mcp.json`；
- enable 两个 dedicated listening-volume Tools / disable 三个 raw volume Tools 的真实 frontend policy；
- Qwen cold-start 后真实工具目录检查；
- 直接 Tool、local voice、Qwen voice、error display 的真实运行验收；
- AutoPlay 自然推进、MPD hardware volume、TTS/follow-up/Target Speaker/Control Center 的真实设备 non-regression；
- 任何有声测试。

这些保持 B9 owning scope。

## 8. B8 放行判断

B8 的软件门禁、静态边界、Context/Control Center 审计和五项 Review Focus 均有实际测试/代码证据；首轮发现的唯一回归已经以测试夹具最小修复完成 RED→GREEN，并通过完整专项回归。

**结论：B8 SOFTWARE PASS；B9 UNBLOCKED。真实部署与最终硬件/语音验收仍必须由 B9 完成。**
