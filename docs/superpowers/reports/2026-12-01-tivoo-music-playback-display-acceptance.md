# Tivoo 音乐播放显示与 ReceiverVolumeDuck 验收报告

**计划：** `docs/superpowers/plans/2026-12-01-tivoo-music-playback-display-implementation-plan.md`
**设计：** `docs/superpowers/specs/2026-12-01-tivoo-music-playback-display-design.md`
**合同矩阵：** `docs/superpowers/specs/2026-12-01-tivoo-music-playback-display-contract-matrix.md`
**验收批次：** B8 软件门禁 + B9 真实 HA / Tivoo / Denon 最终部署与验收
**范围：** B8 保留 mock/unit/static 证据；B9 已部署真实 HA/Tivoo/Denon 并执行可安全自动化的实机验证，无法无损自动化的物理语音/视觉/掉线极端场景明确保留 GAP。

## 结论

**B8 软件门禁：PASS。**

- TMPD-C001～C140 在软件层均有对应实现/测试/静态边界证据；合同 ID 连续完整，`C001..C140` 无缺号。
- 三组计划规定测试全部通过；额外完整 Tivoo HA suite 也通过。
- 未发现需要回到 B0～B7 修复的 owning defect，因此 B8 未修改产品代码。
- `MusicDisplayObserver` 保持只读；未发现 HA service mutation、MPD HTTP/6600、raw SPP、固定网络轮询或周期 entity-registry 扫描。
- `ReceiverVolumeDuck` 的唯一 HA 设备 mutation 是 `media_player.volume_set`；未发现 power/source/mode/mute/MPD mutation。
- 从计划基线 `731eeba` 到 B8 前 HEAD 未修改 `homeassistant/custom_components/mpd_server/` 后端。
- 真实设备行为仍属于 B9；本报告不把 mock service call、HA fake state 或 unit lifecycle 当成真实硬件状态证明。

## 软件测试证据

| Gate | 结果 | 证据 |
|---|---|---|
| B8 Step 1 新增专项 | PASS | 198 passed, 8 warnings |
| B8 Step 2 voice/display 回归 | PASS | 328 passed, 65 warnings |
| B8 Step 3 MPD HA integration 回归 | PASS | 146 passed, 28 warnings |
| 额外完整 Tivoo HA suite | PASS | 1133 passed, 219 warnings |
| 静态边界审计 | PASS | Observer 无 service/network/raw-SPP mutation；Duck service calls = [`volume_set`] |
| 合同矩阵完整性 | PASS | 140 个唯一合同 ID，范围 C001..C140，无缺号/越界 |
| MPD-Server 后端边界 | PASS | 计划基线以来无 `homeassistant/custom_components/mpd_server/` 修改 |

测试 warning 来自 Home Assistant/aiohttp/backoff/pytest-socket 依赖或既有测试提示；本次四个测试门均为 exit code 0，无失败。

### 计划规定命令

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo/test_music_display_rendering.py \
  tests/homeassistant/custom_components/tivoo/test_music_display.py \
  tests/homeassistant/custom_components/tivoo/test_receiver_duck.py \
  tests/homeassistant/custom_components/tivoo/test_display_state.py \
  tests/homeassistant/custom_components/tivoo/test_assist_satellite.py -q
# 198 passed
```

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo/test_p68_display.py \
  tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py \
  tests/homeassistant/custom_components/tivoo/test_p68_local_session.py \
  tests/homeassistant/custom_components/tivoo/test_qwen_lifecycle.py \
  tests/homeassistant/custom_components/tivoo/test_qwen_realtime.py \
  tests/homeassistant/custom_components/tivoo/test_prompt_audio.py \
  tests/homeassistant/custom_components/tivoo/test_tts_lifecycle.py \
  tests/homeassistant/custom_components/tivoo/test_services.py \
  tests/homeassistant/custom_components/tivoo/test_local_volume.py \
  tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py -q
# 328 passed
```

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh \
  tests/homeassistant/custom_components/mpd_server -q
# 146 passed
```

额外非回归：

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo -q
# 1133 passed
```

## 静态边界审计

### MusicDisplayObserver

**PASS**

- 无 `hass.services.async_call(...)`。
- 无 HTTP/HTTPS、MPD `:6600`、socket 直连。
- 无 raw SPP 控制。
- 无 `turn_on/turn_off/select_source/select_sound_mode/volume_mute`。
- 无 `async_track_time_interval` / `async_track_utc_time_change`。
- 唯一新增定时机制是进度跨格的 `loop.call_later(delay, ...)`；回调只使用缓存的 authoritative MPD snapshot，不读取 HA/网络，不属于固定轮询。
- MPD late binding 由 HA state/entity lifecycle 事件驱动。

### ReceiverVolumeDuck

**PASS**

- HA service call 静态解析结果仅为 `media_player.volume_set`。
- 无 Denon power/source/sound-mode/mute mutation。
- 无 MPD pause/play/Queue/AutoPlay mutation。
- 无固定 interval poll、恢复 retry loop。
- pending restore 是重连事件触发的一次性恢复；成功或失败后释放该 pending ownership。

### 既有 sleep 命中

**PASS / 非本计划新增**

`assist_satellite.py` 中扫描到的 `asyncio.sleep(0)` 与 `asyncio.sleep(1)` 分别由 2026-11-16 和 2026-11-13 的既有语音链提交引入；本计划 diff 没有新增这些 sleep。它们不属于 MusicDisplayObserver/ReceiverVolumeDuck 的状态轮询或恢复 retry。

### MPD / AutoPlay / Queue 权威边界

**PASS**

计划基线至当前 HEAD 的改动列表不包含 `homeassistant/custom_components/mpd_server/`。新增显示/Duck 路径没有直接控制 MPD Queue、AutoPlay 或 Playback。

## Review Focus 核销

| Review Focus | 结果 | 主要软件证据 |
|---|---|---|
| late binding add/remove/duplicate | PASS | `test_event_driven_late_binding_tracks_unique_candidate_lifecycle`、`test_bound_mpd_state_removal_clears_and_rebinds_on_state_return` |
| observation update 不误切歌 | PASS | `test_track_identity_uses_only_title_artist_album`、`test_track_change_announces_once_but_observation_resume_and_source_return_do_not` |
| own-write 不污染 restore | PASS | `test_own_duck_and_restore_reports_do_not_become_external_intent` |
| follow-up/successor no restore gap | PASS | `test_receiver_duck_followup_transfers_owner_without_restore`、`test_receiver_duck_local_successor_ignores_stale_old_session_end` |
| pending restore 0.005 difference cancels | PASS | `test_pending_restore_cancels_on_one_native_step_difference`；epsilon 保持 `1e-4` |

## Contract Coverage 核销

| 合同范围 | B8 软件状态 | 证据摘要 |
|---|---|---|
| TMPD-C001～C014 权威/禁止边界 | PASS | 静态审计 + MPD backend unchanged + full Tivoo suite |
| TMPD-C015～C026 联合音乐状态 | PASS | Denon on/source + MPD playing/paused 联合状态、fail-closed、实时 reconcile tests |
| TMPD-C027～C034 进度 | PASS | 16 格、authoritative position、paused freeze、cached snapshot timer tests |
| TMPD-C035～C045 track announcement | PASS | identity dedupe、pause/resume/source return/rebind/voice cover tests |
| TMPD-C046～C058 receiver volume overlay | PASS | baseline、全局来源、TTL replacement、voice hide、ScreenPowerGate tests |
| TMPD-C059～C071 Duck 建立/38% 上限 | PASS | cap、不升低音量、off/unavailable fail-safe、one-shot service tests |
| TMPD-C072～C078 外部音量意图 | PASS | 外部调高 re-duck、调低保持、own-write discrimination tests |
| TMPD-C079～C091 playback/follow-up/final restore | PASS | confirmed wake、prompt/stopped 不提前释放、follow-up/successor ownership tests |
| TMPD-C092～C103 pending restore | PASS | observed duck baseline、epsilon、一个原生 step 取消、off/failure one-shot tests |
| TMPD-C104～C115 Coordinator/画面/SPP | PASS | precedence、global intent、ScreenPowerGate、SPP desired winner replay tests |
| TMPD-C116～C123 startup + MPD late binding | PASS | unique candidate、late add/remove、runtime setup/start failure cleanup tests |
| TMPD-C124～C131 unload/reload | PASS | observer/duck close、timer/listener/intent cleanup、runtime unload/reload tests |
| TMPD-C132～C140 fail-closed / 非目标 | PASS | missing/unavailable/invalid state tests + static audit + full Tivoo/MPD suites |

## HARD ACCEPTANCE / HARD PERFORMANCE 软件门禁

| Gate | B8 状态 | B9 |
|---|---|---|
| MUSIC-STATE | PASS | 真实 MPD/Denon entity 行为 pending |
| PROGRESS | PASS | 真实歌曲 position 与 16×16 显示 pending |
| TRACK | PASS | 手动/AutoPlay 真实切歌 pending |
| VOLUME-OVERLAY | PASS | 遥控器/App/HA 外部调音量显示 pending |
| DUCK-ENTRY | PASS | 真实 Denon 38% 动作 pending |
| DUCK-GLOBAL | PASS | 非 CBL/SAT / 非 DIRECT 实机 pending |
| DUCK-EXTERNAL-VOLUME | PASS | 真实用户调高/调低 pending |
| PLAYBACK-OWNERSHIP | PASS | local TTS/ACK/Qwen 的真实 S3 playback pending |
| FOLLOW-UP | PASS | 真实 follow-up/interruption pending |
| FAILURE-CLEANUP | PASS | 实际播放失败/提前结束观察 pending |
| PENDING-RESTORE | PASS | 可安全制造 unavailable 时的真实 one-shot restore pending |
| MPD-LATE-BINDING | PASS | 真实 integration reload/unavailable→available pending |
| RELOAD | PASS | 真实 Tivoo unload/reload pending |
| PRIORITY | PASS | 真实 Tivoo 16×16 视觉观察 pending |
| PERFORMANCE | PASS | 实机事件/网络行为观察 pending |
| NON-REGRESSION | PASS | B9 部署后的真实系统非回归 pending |

## B8 时点的 B9 Pending

以下是 B8 完成时记录的真实设备待验项；其最终结果见本文后续“B9 最终实机验收”章节：

- 真实 Tivoo 16×16 playing/paused/progress/track/volume 视觉效果。
- 真实 Denon 在约 50% 音量下 confirmed wake 后降到 38% 并最终恢复。
- 真实 Denon <=38% 时不增音量。
- 不同 source / sound mode 下 Duck 仍全局生效。
- Denon 遥控器/App/HA 外部调音量的真实 overlay 与 Duck 外部意图。
- local TTS / local ACK / Qwen 的真实 S3 playback completion 与恢复时序。
- follow-up / interruption 的真实无 restore→re-duck 跳变。
- MPD integration/Tivoo reload 的真实 late binding、baseline 与 cleanup。
- Denon HA unavailable 后 pending restore 的实机验证；若无法安全制造“掉线期间改变一个原生 step”，按计划保留为 mock PASS + MANUAL GAP，不强行折腾设备。

## B8 范围判定

本批未发现产品 owning defect，因此：

- **产品代码修改：无。**
- **真实设备部署/动作：无。**
- **新增 Git 文件：仅本验收报告。**
- **进入 B9 条件：软件 HARD ACCEPTANCE / HARD PERFORMANCE 无阻塞 GAP，满足。**


---

# B9 最终实机验收

**执行窗口：** 2026-12-01 22:33～22:45 CST
**目标：** NAS `192.168.3.94` / Home Assistant / Tivoo S3 `192.168.3.40` / Denon AVR-X1200W
**B9 总结：** **执行完成；最终硬件验收状态为 GAP（不是 FAIL）。**

B8 软件门禁保持 PASS。B9 已完成真实部署以及所有能够在不增加测试后门、不绕过 HA 权限、不反复开关功放的自动化实机项。真实 confirmed wake、local/Qwen/ACK 的物理语音生命周期、follow-up/interruption、active-Duck reload、Denon unavailable pending-restore 和 16×16 肉眼像素效果没有可无损自动注入的权威入口，因此保留 MANUAL GAP，不用 mock 或直接 service call 冒充这些物理链路。

## B9 Step 1 — 最小部署

**PASS**

只部署本计划实际修改/新增的 7 个 Tivoo custom component 文件：

- `assist_satellite.py`
- `display_state.py`
- `__init__.py`
- `llm.py`
- `music_display.py`
- `music_display_rendering.py`
- `receiver_duck.py`

生产侧已有的前 4 个文件在部署前 SHA256 与计划基线 `731eeba` 完全一致，后 3 个文件部署前不存在，因此没有覆盖生产侧独有新改动。部署前备份：

`/volume1/docker/homeassistant/config/tivoo-deploy-backups/music-display-b9-20261201-223347`

部署后 7 个文件 SHA256 与当前 worktree 一致，容器内 `python -m compileall -q /config/custom_components/tivoo` 通过。

Home Assistant 只重启 **1 次**；重启后约 21 秒 HTTP 200，`homeassistant`、`qwen-audio-agent`、`mpd-server` 均为 running。部署后日志没有 Tivoo / ReceiverVolumeDuck / Denon / MPD traceback 或 error；仅有 Home Assistant 对 custom `mpd_server` integration 的既有 warning。

## B9 Step 2 / 11 — startup、late binding、reload

| 子项 | 结果 | 真实证据 |
|---|---|---|
| HA 重启后 Tivoo / MPD / Denon 实体恢复 | PASS | `assist_satellite.tivoo=idle`；`media_player.mpd_server` 可读；Denon entity 可读 |
| 正常启动时唯一 MPD entity | PASS | registry 唯一 `media_player.mpd_server`，platform=`mpd_server` |
| Tivoo runtime 正常 reload/startup cleanup | PASS（normal restart path） | 整体 HA restart 后 integration 正常重建，后续显示/媒体事件均能到真实 S3 |
| 单独 `homeassistant.reload_config_entry` MPD | GAP | 现有 Qwen HA 授权调用该 admin service 返回 HTTP 401；未绕过权限 |
| MPD unavailable→available 强制制造 | GAP | 未为验收停止 MPD backend 或改网络 |
| active Duck 中 Tivoo unload/reload | GAP | 没有真实 confirmed-wake owner，不能把伪造 owner 当实机验收 |

## B9 Step 3 — playing / paused / source / sound mode

**PASS（实体行为 + S3 传输）；视觉像素另列 GAP。**

- Denon 在一次开机窗口内保持 on，不重复 power-cycle。
- `CBL/SAT + DIRECT` 下启动 MPD：
  - 首次观测：`playing`，《20岁30岁40岁》，position `56.454`。
  - 约 4.2 秒后 position `60.951`，增量 `4.497 s`。
- `media_pause` 后连续 2.5 秒 position 固定 `61.327`，增量 0。
- source 只做一次 `CBL/SAT → AUX → CBL/SAT`；状态真实返回 AUX 后再回 CBL/SAT。
- sound mode 只做一次 `DIRECT → STEREO → DIRECT`；source 保持 CBL/SAT。
- source/mode 测试期间 MPD paused，避免无意义出声。

真实 NAS→S3 `192.168.3.40:7777` 抓包：
- play/pause 窗口：42 packets，出现 502 / 56 / 94 byte HA→S3 控制写入及 S3 ACK。
- source/mode 窗口：16 packets，出现 796 / 94 byte HA→S3 控制写入及 S3 ACK。

## B9 Step 4 — progress / track announcement

**PASS（真实 MPD + S3 传输）；肉眼滚动内容另列 GAP。**

- 手动切歌：`20岁30岁40岁 → 心太软`，状态真实变更。
- 同曲 pause→resume：暂停与恢复均为《心太软》，identity 未变化。
- AutoPlay：把《心太软》seek 至曲尾前约 1.2 秒，未调用 next；随后 MPD 自动进入《我知道》，证明真实自然续播仍工作。
- 最后再次 pause，`我知道` 停在约 2.527 秒。
- track 测试抓包：46 packets / 17,496 bytes，出现 352 byte 以及 2,647 byte 的大块 HA→S3 显示传输，并有 S3 ACK；符合滚动文字/动画类命令的真实链路特征。
- play/pause 抓包中控制写入并非每秒出现，未观察到逐秒网络刷新；position 仍按 HA authoritative state 连续推进。

## B9 Step 5 — receiver volume overlay / ScreenPowerGate

**PASS（真实 HA 外部音量事件 + 真实 S3 gate 传输）；肉眼图标另列 GAP。**

MPD 保持 paused 时通过 HA 外部入口连续设置 Denon `25% → 25.5% → 26%`，最终实体稳定为 `0.26`。随后：

1. `tivoo.set_screen_power(false)`；
2. Denon 外部设置到 `28%`；
3. 屏幕 OFF 窗口内没有任何 HA→S3 显示写入；
4. `tivoo.set_screen_power(true)` 后先发 17 byte 开屏帧，再立即发 91 byte 最新音量显示帧。

抓包时间线中，关屏命令后直到开屏前只有设备侧 ACK，没有 28% overlay 写入；开屏后只恢复最新值，符合 ScreenPowerGate 和 latest-winner replay 合同。


## B9 Step 6 — Duck 基本场景

**真实 AVR actuator path：PASS；confirmed-wake Duck lifecycle：GAP。**

在 MPD 始终 `paused` 的条件下，通过 ReceiverVolumeDuck 实际使用的唯一 mutation 路径 `media_player.volume_set` 验证 Denon：

`0.50 → 0.38 → 0.50`

三次目标值均被真实 Denon entity 精确观察到。这个结果证明 38% 目标值及恢复值能够通过生产 HA/Denon 路径真实落地。

本项不把直接 service call 冒充 confirmed wake，因此以下仍为实机 GAP：

- 约 50% 音量下真实 confirmed wake 自动降到 38%，最终物理播放结束后自动恢复。
- <=38% 时真实 confirmed wake 不增音。
- source 非 CBL/SAT / sound mode 非 DIRECT 时由真实 confirmed wake 触发同样 Duck。
- VAD / 未确认 wake 不触发 Duck 的物理入口观察。

`assist_satellite.tivoo` 当前 `supported_features=0`，HA 通用 `assist_satellite.announce/start_conversation` 不是这台设备的合法测试入口；仓库/S3 固件也未发现既有 wake 注入测试入口。本批未为验收增加测试后门。

## B9 Step 7 / 8 / 9 — local/Qwen/ACK、follow-up/interruption、Duck 期间用户音量意图

**MANUAL GAP；B8 软件合同仍 PASS。**

部署后的 Control Center 当日日志中没有新的真实语音 turn，因此无法把部署前旧 turn 当作 B9 证据。没有合法自动 confirmed-wake owner 时，也不能真实建立 ReceiverVolumeDuck ownership 再验证：

- local HA TTS response；
- local action acknowledgement；
- Qwen response；
- S3 physical playback completion 后才恢复；
- ready/follow-up prompt completion 不误恢复；
- follow-up successor 无 restore→duck 跳变；
- interruption/stopped 不提前恢复；
- Duck 期间用户调高后 re-duck、最终恢复新目标；
- Duck 后用户调低并最终保持低值。

这些行为在 B8 已由 unit lifecycle / mock HA 完整覆盖；B9 不将软件测试重复记成硬件 PASS。

## B9 Step 10 — pending restore

**MANUAL GAP；按计划不强行制造。**

未通过关闭 Denon、阻断网络、停 integration 或其它破坏性方式制造 active-Duck 后的 HA unavailable。没有真实 confirmed-wake Duck ownership 时，即使强制 unavailable 也无法形成计划要求的真实 pending-restore 链。

软件侧 B8 已覆盖：

- 只有观察到真实 duck volume 才创建 pending restore；
- observed duck 值重连后 one-shot restore；
- 相差一个 Denon native step（0.005）即取消旧恢复意图；
- off / service failure 的 fail-safe 和一次性释放。

因此 B9 依计划保留 mock PASS + MANUAL GAP，不为凑验收反复折腾功放或网络。

## B9 Step 11 — unload / reload

**PARTIAL / GAP。**

- 完整 HA restart 后 Tivoo integration、MusicDisplayObserver、ReceiverVolumeDuck 均重新建立；后续 MPD/source/mode/volume 事件均能产生真实 S3 控制流，normal startup/reload path 通过。
- 单独 MPD `homeassistant.reload_config_entry` 使用现有 Qwen→HA 授权调用时返回 HTTP 401。未读取或绕过管理员凭据。
- active Duck unload/reload 因没有真实 active Duck owner 未执行。
- 未为 reload 验收制造 SPP 断连；当前真实 S3 控制写入与设备 ACK 已证明 transport 正常。

## B9 Step 12 — 非回归

**PASS（已执行范围）。**

- MPD Queue/AutoPlay：手动切歌后，把《心太软》seek 到曲尾，未调用 next 即自然进入《我知道》，AutoPlay 真实工作。
- 为恢复测试前状态，使用 MPD-Server 自身权威 `search` + `play_song` 找回唯一歌曲《20岁30岁40岁》，未直接改 MPD queue/backend。
- 本分支自计划基线起没有修改 `homeassistant/custom_components/mpd_server/`。
- Denon source / sound mode / volume 标准 HA service 均真实工作。
- ScreenPowerGate OFF 抑制 overlay、ON replay latest winner 已由真实 S3 抓包证明。
- HA / Qwen / MPD-Server 容器运行正常，部署后无新增 Tivoo/Denon/MPD traceback 或 error。
- 未刷写 ESP32、未修改 Qwen frontend tool surface、未修改 MPD-Server backend。

## HARD ACCEPTANCE / HARD PERFORMANCE — B9 最终状态

| Gate | B9 最终状态 | 实机结论 |
|---|---|---|
| MUSIC-STATE | PASS | 真实 MPD playing/paused + Denon on/source 联合状态与 S3 写入已验证 |
| PROGRESS | PASS / visual GAP | position 真实推进、pause freeze、非逐秒 S3 写入已验证；像素观感未肉眼确认 |
| TRACK | PASS / visual GAP | 手动切歌、自然 AutoPlay、同曲 pause→resume + 大块 S3 显示传输已验证；滚动文字像素未肉眼确认 |
| VOLUME-OVERLAY | PASS / visual GAP | 外部音量事件、latest replacement、ScreenPowerGate OFF/ON replay 已由真实 S3 流量验证；图标像素未肉眼确认 |
| DUCK-ENTRY | GAP | 0.50→0.38→0.50 actuator path PASS；真实 confirmed-wake owner 未自动触发 |
| DUCK-GLOBAL | GAP | source/mode 本身实机可切换；缺真实 confirmed-wake Duck 触发 |
| DUCK-EXTERNAL-VOLUME | GAP | 缺 active-Duck owner 下真实用户音量意图 |
| PLAYBACK-OWNERSHIP | GAP | 部署后无 local/Qwen/ACK 实际语音 turn |
| FOLLOW-UP | GAP | 部署后无真实 follow-up/interruption turn |
| FAILURE-CLEANUP | GAP | 未主动制造真实语音播放失败/提前结束 |
| PENDING-RESTORE | GAP | 未强制制造 active-Duck + Denon unavailable |
| MPD-LATE-BINDING | PARTIAL / GAP | 正常 HA restart 唯一 entity 绑定 PASS；单独 reload 受现有授权 HTTP 401 限制 |
| RELOAD | PARTIAL / GAP | normal restart/rebuild PASS；active-Duck unload/reload 未执行 |
| PRIORITY | GAP | S3 transport/gate 已真实验证；16×16 最终肉眼视觉优先级未人工观察 |
| PERFORMANCE | PASS | 无固定轮询/逐秒显示写入迹象；实机事件驱动 S3 传输正常 |
| NON-REGRESSION | PASS | AutoPlay、Denon controls、ScreenPowerGate、HA/Qwen/MPD 容器均正常 |

## 最终 GAP 判定

B9 的剩余 GAP 都属于无法在当前授权和现有生产接口下无损自动完成的**物理/人工观察场景**，未发现对应的已知产品 defect：

1. 真实 confirmed wake 建立 Duck ownership 后的 38% / restore 全生命周期。
2. local TTS / local ACK / Qwen 的真实 S3 playback completion 与 restore 时序。
3. follow-up / interruption / active-Duck external-volume intent。
4. active-Duck + Denon unavailable 的 pending restore。
5. MPD 单独 config-entry reload / unavailable→available（现有授权返回 401）。
6. 16×16 playing / paused / track text / volume icon 的肉眼像素效果与最终视觉 priority。

这些项保持 GAP，不猜 PASS，也不通过新增测试后门、绕过 HA 权限、频繁 power-cycle 或断网来人为制造。

## 设备动作与状态还原

### Denon 电源动作

本批严格收敛为 **1 个完整电源周期**：

`off → on → off`

HA Recorder 从 22:33 之后只记录到一次 `off→on`（约 22:36）和一次 `on→off`（约 22:44）；中间多条 `on` 记录只是 source/mode/volume 属性更新，没有第二次 power-cycle。

### 最终还原状态

- MPD：`paused`
- 曲目：`20岁30岁40岁`
- position：`53.462` 秒
- Denon：`off`
- Denon 关机前：`CBL/SAT + DIRECT + 45%`
- Tivoo assist satellite：`idle`
- Tivoo screen：已恢复 ON
- `homeassistant` / `qwen-audio-agent` / `mpd-server`：running

## 用户追加的禁有声约束

用户在 B9 实机播放类验证完成后追加要求：**禁止继续播放音乐发出声音**。从该要求收到后：

- 未再调用 MPD `media_play` / `media_next_track` / seek-to-end 等播放动作；
- 重新读取真实状态确认 `media_player.mpd_server=paused`、`media_player.ke_ting_denon_avr_x1200w=off`；
- 后续仅执行本地 pytest、报告/Git 检查与提交，不再操作功放或触发音乐输出。

因此，本文前述真实 playing/progress/track/AutoPlay 证据均来自该追加约束**之前**已经完成的 B9 验证，不代表收到约束后仍继续有声测试。

## B9 最终结论

**B9 执行完成，最终状态为 GAP，不是 FAIL。**

真实部署、MPD/Denon 联合音乐状态、progress/pause、手动切歌、AutoPlay、source/mode、全局音量 overlay、ScreenPowerGate、S3 控制传输、Denon 38% actuator path 与非回归均取得真实设备证据。未发现需要回到 B0～B7 修复的 owning defect。

剩余项全部如上明确保留 MANUAL / AUTHORIZATION GAP；本批不以 mock 代替硬件、不以旧日志代替部署后验证，也没有为凑 PASS 扩大实现范围。


## 最终软件验证（B9 提交前 fresh run）

以下命令均在 ccc worktree 本地测试环境执行，不连接或控制真实音乐播放：

- B9 专项：`198 passed, 8 warnings`
- 完整 Tivoo HA suite：`1133 passed, 219 warnings`
- MPD HA integration suite：`146 passed, 28 warnings`

三组均 exit code 0。warning 为 Home Assistant / aiohttp / backoff / pytest-socket 既有依赖或测试提示，没有失败。
