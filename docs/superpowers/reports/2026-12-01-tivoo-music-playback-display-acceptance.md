# Tivoo 音乐播放显示与 ReceiverVolumeDuck 软件验收报告

**计划：** `docs/superpowers/plans/2026-12-01-tivoo-music-playback-display-implementation-plan.md`
**设计：** `docs/superpowers/specs/2026-12-01-tivoo-music-playback-display-design.md`
**合同矩阵：** `docs/superpowers/specs/2026-12-01-tivoo-music-playback-display-contract-matrix.md`
**验收批次：** B8 — 软件合同总验收与静态边界审计
**范围：** 仅 mock HA / unit lifecycle / 静态审计；未部署真实 HA/Tivoo/Denon。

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

## B9 Pending / 当前 GAP

以下不是 B8 软件缺口，而是计划明确要求真实 HA/Tivoo/Denon 才能完成的最终验收，因此当前统一标记为 **B9 pending**：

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
