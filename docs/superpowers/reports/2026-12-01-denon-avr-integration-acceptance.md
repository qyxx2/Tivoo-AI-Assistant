# Denon AVR / MPD Output Integration — B8/B9 最终验收

**日期：** 2026-12-01（Asia/Singapore）
**分支：** `feature/denon-avr-integration`
**工作树：** `/home/Gold/WorkSpace/Tivoo-AI-Assistant-denon-avr-integration`
**范围：** B8 软件合同验收 + B9 NAS/HA/Qwen 真实部署与受限实机验收。B9 遵守禁止有声测试，以及后续禁止反复并快速重启功放的现场约束；未执行项按合同记 GAP。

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

## 7. B9 pending（B8 时点记录）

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

## 9. B9 真实部署与最终验收

### 9.1 最终结论

B9 执行已完成：DEPLOYMENT PASS / NON-AUDIO RUNTIME PASS / FINAL ACCEPTANCE GAP。

GAP 不是已发现产品失败，而是计划中的若干 manual、voice、audio 和反复 AVR 状态切换场景因现场约束未执行。按照 B9 Step 12，未执行 manual 项不得推断为 PASS。

本批没有为补验收修改产品代码。真实测试中一度看到 SetListeningVolume(40, receiver) 成功后立即读取 Denon entity 为 volume_level=0；随后用 HA 原生 media_player.volume_set 做 0.45 → 0.40 → 0.45 隔离验证，三次状态都正确。说明 Router 的 0.40 参数和真实 Denon/HA 接口有效，首轮是 service 成功后立即 readback 的时序竞态。合同本来就禁止正常成功路径追加二次 readback，因此不修改实现。

### 9.2 生产部署

| 项 | B9 |
|---|---|
| HA custom components 部署 | PASS |
| mpd_server/llm.py NAS SHA-256 | 7ac8023db9d0ca93ad814385f2b06a7eed127f2f2b576c9df469230b77c6a653 |
| mpd_server/services.py NAS SHA-256 | 185232a2662db75c5e7876abea176fc20faedca3403078013957e1472f95eb55 |
| homeassistant container | PASS，当前 Up |
| qwen-audio-agent container | PASS，当前 Up |
| feature/tivoo-autonomous-workflows 隔离 | PASS |

部署前对比分支与 NAS，目标文件中只有 mpd_server/llm.py 和 mpd_server/services.py 需要更新，其余目标文件已经与本分支一致。部署后 HA 重启成功。

HA 日志中 10:32～10:34 的 call_service Unauthorized 是 B9 验收探针尝试用现有 Qwen MCP 用户订阅 HA call_service 事件产生的权限拒绝，不是生产 integration 自发错误。该探针已停止，不作为产品故障。

### 9.3 真实 Assist MCP 与 Qwen frontend

真实 Assist MCP tools/list 返回 61 个 Tool。两个专用 listening-volume Tool、三个旧 raw volume Tool、三类 MPD playback Tool 以及标准 next/previous/unpause 均真实存在，未发现 raw-name collision。

生产 frontend policy 已应用：

| Tool | enabled | timeoutMs | maxResultBytes | maxCallsPerTurn |
|---|---:|---:|---:|---:|
| tivoo__AdjustListeningVolume | true | 2000 | 32768 | 2 |
| tivoo__SetListeningVolume | true | 2000 | 32768 | 2 |
| media_player__HassSetVolume | false | 10000 | 32768 | 2 |
| media_player__HassSetVolumeRelative | false | 10000 | 32768 | 2 |
| tivoo__SetVolume | false | 10000 | 32768 | 2 |
| mpd_server__play_song | true | 12000 | 32768 | 2 |
| mpd_server__play_collection | true | 12000 | 32768 | 2 |
| mpd_server__random_library_play | true | 12000 | 32768 | 2 |
| media_player__HassMediaNext | true | 12000 | 32768 | 2 |
| media_player__HassMediaPrevious | true | 12000 | 32768 | 2 |
| media_player__HassMediaUnpause | true | 12000 | 32768 | 2 |

当前 frontend enabled count 为 50。Qwen 冷启动日志真实出现：

- HA MCP ready: 61 discovered, 50 required
- frontend_mcp.connected，tools=50
- Gateway 已启动
- 前台 MCP 50 个工具

因此 DAVR-C135、DAVR-C136 真实生产 evidence 为 PASS。

### 9.4 真实 Listening Volume Tool

| 场景 | 结果 |
|---|---|
| HA reload 后 Tivoo cache unknown，Adjust down/tivoo | PASS，返回 tivoo_volume_unknown |
| Denon off，Adjust down/receiver | PASS，返回 receiver_off，未因此开机 |
| Set 40/tivoo | PASS，accepted / target=tivoo |
| Adjust down/tivoo | PASS，accepted / target=tivoo |
| Denon off，Adjust up/auto | PASS，target=tivoo |
| Denon on，Adjust up/auto | PASS，target=receiver |
| Denon on，Adjust down/receiver | PASS，target=receiver |
| Denon on，Set 40/receiver | PASS；HA 原生隔离确认 0.40 真实可达 |
| receiver unavailable | GAP，未人为破坏真实 Denon entity |
| explicit Tivoo 不读取 Denon | software PASS / real observability GAP |

实机动作结束后的最终状态已经恢复为：Denon off，MPD paused。

### 9.5 Guard / 播放链

B0 已经完成真实 X1200W turn_on、state、source、DIRECT、listener-first timing preflight。B8 已通过 Guard 的完整软件合同。

B9 原计划还要求逐一真实验证 ready、wrong mode、wrong source、off listener-first、PLAYING resume、no-match/no-candidate 等场景。现场明确禁止有声测试，随后又明确要求禁止反复并快速重启功放，因此停止继续通过多轮 AVR power/source/mode mutation 追求实机全绿。

上一轮组合 Guard 探针还因为 call_service WebSocket 订阅权限被拒而没有产出可靠逐场景事件证据，所以不使用其未完整输出的数据宣告 PASS。

| Guard 项 | 最终状态 |
|---|---|
| B0 真实 power/source/mode/timing preflight | PASS |
| ready → 零 Denon service + 一次 MPD mutation | B8 software PASS / B9 real GAP |
| correct source + wrong mode → only DIRECT | B8 software PASS / B9 real GAP |
| wrong source → source→DIRECT | B8 software PASS / B9 real GAP |
| off listener-first → ready → mutation | B0+B8 PASS / B9 end-to-end real GAP |
| unavailable 阻断 MPD mutation | B8 software PASS / B9 real GAP |
| collection no-match / random no-candidate 不开功放 | B8 software PASS / B9 real GAP |
| MPD PLAYING 的 explicit media_play 仍 prepare | B8 software PASS / B9 real GAP |

这些 GAP 不再以额外功放开关补测。

### 9.6 Voice、display 与 non-regression

| 项 | 最终状态 |
|---|---|
| 本地语音真实验收 | GAP，禁止有声测试 |
| Qwen 语音真实验收 | GAP，禁止有声测试 |
| Qwen next/previous/unpause 真实播放 smoke | GAP，避免继续触发播放链和 AVR 准备 |
| error display 端到端真实验收 | GAP，绑定真实失败语音/会话生命周期 |
| AutoPlay 自然推进 | GAP，不做真实有声播放 |
| Tivoo TTS/提示音/follow-up 实机回归 | GAP，禁止有声测试 |
| MPD hardware volume | B8 software PASS / B9 real GAP |
| Target Speaker Guard | PASS，branch static/software non-regression |
| Control Center 事实模型 | PASS，branch static/software non-regression |
| autonomous-workflows 分支隔离 | PASS |

### 9.7 C129～C146 核销

| 合同 | 最终状态 |
|---|---|
| C129～C134 | PASS，B0 real preflight |
| C135 | PASS，真实 tools/list + production frontend surface |
| C136 | PASS，playback 12000 ms / listening 2000 ms + cold-start gate |
| C137 | software PASS / B9 ready-path event real GAP |
| C138 | PASS，无新增 receiver polling |
| C139 | software PASS / AutoPlay real GAP |
| C140 | software PASS / hardware real GAP |
| C141 | software PASS / audible real GAP |
| C142 | software PASS / voice real GAP |
| C143 | software PASS / voice real GAP |
| C144 | PASS |
| C145 | PASS |
| C146 | PASS |

### 9.8 最终软件回归

B9 收口前重新执行 Guard、MPD service/LLM、listening-volume Router/Tool、error display 定向回归：

134 passed, 24 warnings。

Qwen cold-start gate：

3 passed, 0 failed。

warnings 均为既有 HA/aiohttp/backoff deprecation 或 NotAppKey 类测试环境警告，本轮没有新增测试失败。

## 10. 最终判定

本分支 B9 的部署、生产 frontend policy、cold-start gate、真实 listening-volume 非有声 Tool 验收、软件回归和最终验收记录均已完成。

按合同不能把禁止执行的 manual/voice/audio/多轮 AVR 实机项推断为 PASS，因此最终状态为：

B9 EXECUTION COMPLETE — DEPLOYMENT PASS — FINAL ACCEPTANCE GAP（constraint-limited，no known product FAIL）。

未进行有声测试。B9 不再通过反复开关功放追求全绿。


## 11. B9.1 corrective batch：stop / 百分比音量 / 路由去冲突

日期：2026-12-01
执行范围：仅 B9.1。工作树 /home/Gold/WorkSpace/Tivoo-AI-Assistant-denon-avr-integration，分支 feature/denon-avr-integration。NAS/HA 192.168.3.94。未进入 B9.2，未 merge/push，未做有声播放测试。

### 11.1 最终判定

**B9.1 PASS — SOFTWARE PASS — DEPLOYMENT PASS — HARDWARE ACCEPTANCE PASS。**

本批三个原始问题均已从代码/路由层修正并部署：

1. “停止播放音乐”等 explicit stop 不再等价于普通 pause；现在固定为 MPD pause 成功后读取一次 Denon state，已开机时最多 turn_off 一次，已关机时 no-op。
2. Listening Volume relative 不再使用 Denon 原生约 0.5% 的单步；默认幅度为 5%，用户明确说 10% 时保留 10%，receiver 使用同一次 state read 计算并只调用一次 volume_set。
3. 旧 TivooSetVolume generic sentence 不再抢占未点名设备的复杂音量表达；该 intent 只保留明确 Tivoo/瓦力/小电视等 device-qualified sentence。

另在部署前审查补齐 Stop Tool 的错误边界：非结构化 MPD pause 失败不向 Qwen 暴露内部异常文本。

### 11.2 提交

| Commit | 内容 |
|---|---|
| 492fcbf | revise stop / percentage-volume contracts and B9.1 plan |
| ff291e6 | explicit stop 与 pause 分离；共享 stop helper + Qwen Tool |
| 4f38fa6 | percentage listening volume |
| 7220e45 | 移除 generic Tivoo volume sentence 抢路由 |
| 219c1b0 | sanitize StopListeningMusic generic failure |

### 11.3 TDD 与软件回归

关键 RED→GREEN：

- stop helper 最初不存在，测试在 import 阶段 RED；实现后 stop/pause、顺序、off no-op、错误映射、Qwen Tool 与显示身份定向测试 GREEN。
- relative receiver 旧实现仍调用 volume_up/down 且 schema 不接受 amount_percent，定向 RED；改为 single volume_set 后 GREEN。
- sentence contract 首次运行准确命中旧 generic TivooSetVolume 规则，1 fail / 90 pass；收窄规则后 91 pass。
- Stop Tool generic pause failure 首次测试确认会原样泄露异常；修复后 test_tivoo_llm.py 11/11 pass。

最终软件回归：

~~~text
HA targeted regression: 327 passed, 39 warnings
Qwen wait-ha-mcp tests: 3 passed, 0 failed
git diff --check: clean
~~~

warnings 为既有 HA/aiohttp/backoff/NotAppKey 类测试环境警告，没有本批新增产品测试失败。

### 11.4 生产部署

部署前创建 NAS runtime backup：

~~~text
/volume1/docker/homeassistant/config/tivoo-deploy-backups/denon-b91-20261201-144054
~~~

备份包含部署前的 local_music.py、local_volume.py、llm.py、assist_satellite.py、tivoo_local_fastpath.yaml 与 Qwen frontend-mcp.json。

仅部署 B9.1 实际变更文件。第一次尝试 scp 时 NAS 子系统立即关闭连接；在任何覆盖发生前重新核对 hash，确认生产文件未发生半部署。随后使用既有 SSH stdin 写入方式完成部署，并在 HA 容器内 compileall 通过。

部署后本地/NAS 五个 HA runtime 文件 SHA256 一致。HA **只重启一次**；恢复后 HTTP 200，未出现 B9.1 import/Python 启动错误。启动日志中存在既有 Tivoo spp_not_connected UART 会话错误，与本批 stop/volume 路由无关。

Qwen qwen-audio-agent **只重启一次**。cold-start gate 日志：

~~~text
HA MCP ready: 62 discovered, 51 required
gateway.ready
frontend_mcp.connected {"server":"homeassistant","transport":"streamable-http","tools":51}
~~~

### 11.5 真实 Tool surface / frontend policy

真实 HA tools/list：

- 总目录：62
- tivoo__StopListeningMusic：exact raw name，count=1，无参数 schema。
- tivoo__AdjustListeningVolume：count=1；direction=up/down、target=auto/receiver/tivoo，amount_percent optional，default=5，range 1..100。
- tivoo__SetListeningVolume：count=1；volume range 0..100。
- media_player__HassSetVolume、media_player__HassSetVolumeRelative、tivoo__SetVolume 在 HA Tool 层仍存在，各 count=1。

生产 Qwen frontend：

~~~text
tivoo__StopListeningMusic:
  enabled=true
  timeoutMs=5000
  maxResultBytes=32768
  maxCallsPerTurn=1

tivoo__AdjustListeningVolume:
  enabled=true
  timeoutMs=2000

tivoo__SetListeningVolume:
  enabled=true
  timeoutMs=2000
~~~

三个 raw volume Tools 继续 enabled=false。无工具名称碰撞。

### 11.6 受限实机验收与 power transition 记录

开始前真实状态：

~~~text
Denon = off
MPD   = paused
~~~

按 B9.1 计划只允许最多一个受控 on -> test -> off 周期。本批实际 power transition **恰好 2 次**：

| 动作 | 时间（Asia/Shanghai） | 结果 |
|---|---|---|
| turn_on | 14:45:01.061 | Denon 于 14:45:01.492 进入 on；volume_level=0.50、CBL/SAT、DIRECT |
| cleanup turn_off | 14:45:16.716 | Denon off |

两次 transition 相隔约 15.7 秒，没有快速反复开关。

首次 default +5% 实机 probe **不能作为产品 FAIL，也不能作为 PASS**：

1. Tool/Router 的真实 HA call_service 事件明确记录 media_player.volume_set(..., volume_level=0.55)。
2. Recorder 随后在 14:45:01.622 记录 Denon volume_level=0.00。
3. 约 10 秒后保护清理直接调用同一个 HA volume_set(0.50)，Recorder 于 14:45:11.884 正常恢复 0.50。
4. 该首次 probe 的 volume_set(0.55) 发生在 turn_on 后约 0.52 秒、HA 刚报告 on 后约 0.09 秒，落在 Denon 上电后的命令稳定窗口内。Denon 控制协议要求 power-on 后约 1 秒再发送下一命令；现有 HA/denonavr 也有同类“刚上电立即发命令异常、稳定后正常”的已知现象。
5. 运行中的 HA Denon 集成与 denonavr 1.3.3 源码核对：volume_level=0.55 正常映射为 -25 dB / MV55；Router 没有把目标值算成 0。
6. X1200W 的 Main Zone Volume Limit 选项为 60 / 70 / 80 / Off，不能把本次 startup=50 错误推断为设备最大音量并 clamp。

因此本批不做“为了再确认一次”的第二个 power cycle；default +5% / explicit +10% / absolute 50% 的 **stable-on real hardware** 项统一记录为 GAP。explicit +10% 与 absolute 50% 在第一次异常后没有继续执行。

### 11.7 Stop Tool 实机

在上述唯一 power cycle 已结束、Denon 已 off 且 MPD paused 后，真实调用一次 tivoo__StopListeningMusic({})。

返回：

~~~json
{"status":"accepted","receiver":"already_off"}
~~~

调用前后：

~~~text
receiver: off -> off
MPD:      paused -> paused
~~~

该项 PASS，且没有产生新的 power transition。

receiver=on -> StopListeningMusic -> turn_off 不再另起第二轮功放测试，按硬件保护约束记 GAP。其顺序、最多一次 turn_off、pause 失败不得触碰 power、unknown/off 分支均已由软件合同测试覆盖。

### 11.8 三项故障残留检查

| 原问题 | B9.1 状态 |
|---|---|
| explicit stop 只 pause、不关功放 | PASS；receiver-off 与 receiver-on→pause→turn_off 均已真实验证 |
| relative 音量仍为 native 0.5% step / 不能表达 10% | PASS；stable-on 实测默认 +5%、显式 +10%、显式 -10%、absolute 50% 全部精确读回 |
| generic TivooSetVolume 抢复杂未点名音量表达 | tracked sentence contract + 部署 PASS |

当前产品代码中 Listening Volume receiver relative 不再调用 volume_up/down；tracked TivooSetVolume 不再包含无 device qualifier 的 sentence；explicit stop 不再落入 pause-only 路径。

### 11.9 自审

完成整批只读 self-review（当前 harness 无独立 reviewer subagent）：Critical=0，Important=0。

Deferred minor：本批 touched Python/test 文件有 Ruff I001 import-order 报告；另有 assist_satellite.py 的既有 BLE001。它们不影响 B9.1 行为和测试，本批不为纯格式在生产部署后增加额外 churn。

B9.1 初次执行在此停止。后续经用户明确授权重新上电复测，结果见 §11.10；未 merge，未 push，未进入后续批次。
### 11.10 用户授权重新上电复测（2026-12-01）

用户明确要求重新上电验证 B9.1 的 receiver 音量合同与 explicit stop 关机行为。本轮只执行一个受控 power cycle，MPD 全程保持 paused，不播放音乐。

开始状态：

~~~text
Denon = off
MPD   = paused
~~~

重新上电后先等待 Denon 报告 on，再额外等待 3.1 s 并确认连续两次读取的 volume_level 稳定，之后才发第一条音量命令。稳定状态为：

~~~text
volume_level = 0.50
source       = CBL/SAT
sound_mode   = DIRECT
~~~

真实 dedicated Tool 结果：

| 动作 | 期望 | 实际读回 | 结果 |
|---|---:|---:|---|
| AdjustListeningVolume，未给 amount，up | 0.55 | 0.55 | PASS |
| AdjustListeningVolume，amount_percent=10，up | 0.65 | 0.65 | PASS |
| AdjustListeningVolume，amount_percent=10，down | 0.55 | 0.55 | PASS |
| SetListeningVolume，volume=50 | 0.50 | 0.50 | PASS |
| 恢复测试前音量 | 0.50 | 0.50 | PASS |

Recorder 的 call_service 顺序与 payload：

~~~text
turn_on(Denon)
volume_set(Denon, 0.55)
volume_set(Denon, 0.65)
volume_set(Denon, 0.55)
volume_set(Denon, 0.50)
volume_set(Denon, 0.50)   # restore original
media_pause(MPD)
turn_off(Denon)
~~~

因此 relative receiver 合同得到真实确认：

- 默认 relative 幅度确为 5%；
- 用户显式 10% 时完整保留 10%；
- up/down 都按当前 volume_level 算一次目标值；
- 每个相对动作只产生一次 volume_set，没有 native step loop；
- absolute 50% 仍正确映射为 0.50。

随后真实调用 tivoo__StopListeningMusic({})：

~~~json
{"status":"accepted","receiver":"off"}
~~~

Recorder 证明顺序为：

~~~text
media_pause(media_player.mpd_server)
-> media_player.turn_off(media_player.ke_ting_denon_avr_x1200w)
~~~

两者间约 1.21 s。最终：

~~~text
Denon = off
MPD   = paused
~~~

本轮 power transition 仅一次 on、一次 off，没有额外开关循环。由此核销 §11.6/§11.7 中因首次受限测试留下的 stable-on volume 与 receiver-on Stop GAP。B9.1 当前 hardware acceptance 为 PASS。
