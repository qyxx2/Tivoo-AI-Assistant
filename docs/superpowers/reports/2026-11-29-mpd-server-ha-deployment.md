# B8 MPD-Server → Home Assistant 真实部署验收报告

日期：2026-11-29

## 结论

**B8 状态：BLOCKED，但已排除需要修改 MPD-Server 的 software GAP。**

HA `mpd_server` integration 已成功部署、配置并加载；实体、只读状态、硬件音量和 `mpd_server.search` 均得到真实 NAS 证据。初始 `UNBOUND` 状态下 `play_song` / `play_collection` 确实触发了 `PLAYBACK_RECONCILIATION_FAILED`，但随后使用现有 public `POST /api/playback/stop` 正式收口旧 execution 后，再次 `play_song` 已不再触发该 reconciliation 错误，而是继续执行到最终 `playid`。最终失败原因变为独立的 ALSA 硬件错误：NAS 当前没有任何 sound card，USB DAC 已从 USB 总线消失，MPD 无法打开 `hw:0,0`。因此当前无需修改 MPD-Server 或 HA integration；B8 仅被真实 DAC 不在线阻断。

## 部署基线

- Tivoo-AI-Assistant branch：`feature/mpd-server-ha-integration`
- B8 开始 commit：`48961c341beae50f443583e96c78feb07c23ba59`
- Home Assistant：`ghcr.io/home-assistant/home-assistant:2026.11.0`
- HA config：`/volume1/docker/homeassistant/config`
- integration：`/volume1/docker/homeassistant/config/custom_components/mpd_server`
- config entry：title `MPD Server`，host `127.0.0.1`，port `18000`，已 `loaded`
- entity：`media_player.mpd_server`
- MPD-Server image：`ghcr.io/qyxx2/mpd-server:sha-50a52b31f4a0d80b2484ebc233698a4e5fc555a6`
- MPD-Server OCI revision：`50a52b31f4a0d80b2484ebc233698a4e5fc555a6`
- MPD：0.23.5；`/api/health` 为 `ok`，MPD connected，library sync `SYNCED`
- 部署前 HA integration 回归：`123 passed, 28 warnings in 5.35s`

没有修改 Qwen production config、ESP32 firmware、MPD-Server code 或 MPD-Server database schema。

## Step 1：HA integration 部署

**PASS。**

仅将仓库中的 `homeassistant/custom_components/mpd_server` 部署到 HA custom component 目录，并重启 HA。config flow 使用 public HTTP API 地址 `127.0.0.1:18000` 创建条目；没有配置 MPD 6600。条目状态为 `loaded`。

HA 日志只有 Home Assistant 对 custom integration 的常规未认证警告，没有 `mpd_server` setup error。

## Step 2：实体 / 权威状态对照

**PARTIAL PASS；position 的空值是正确合同结果，不是 HA 缺陷。**

部署后同一时刻观测：

- HA entity state：`paused`
- MPD-Server `playback.state`：`PAUSED`
- HA title：`FIRESTARTER`
- MPD-Server current song：`FIRESTARTER`
- HA volume：`0.71`
- MPD-Server hardware volume：`71%`

初看 HA `media_position=None`，而业务 `playback.position_seconds=179.854`。进一步读取真实 `playback_observation` 后确认：

- `sync_status=UNBOUND`
- `freshness=unknown`
- `position_seconds=null`
- `duration_seconds=null`
- `control_target=null`
- `reconciliation_required=true`

因此 HA 不暴露 position 是符合 MSHA-C34 / confirmed-observation 语义的正确行为；不能把业务提交态 position 冒充已确认 MPD observation。

当前业务 current 与 MPD actual current 的 URI 相同，actual state 也是 paused，但 execution binding 已丢失：

- business current song id：`581c3aa5-e40a-4998-8f4e-42e6bb018365`
- business queue current：position `0`
- actual MPD current：entry id `11`，position `0`
- business queue revision：`751`
- business queue item count：`507`
- `bound_queue_item_id=null`

realtime WebSocket 在 HA integration 加载时真实连接成功。后续恢复实测证明 `UNBOUND` 本身不要求修改 MPD-Server：一次 public explicit stop 后，原 play_song takeover 已能够继续到最终 `playid`。

## Step 3：标准控制真实验收

**BLOCKED BY HARDWARE / NOT COMPLETED。**

初始 snapshot 没有合法 `playback_observation.control_target`，因此 resume/seek 没有绕过 target。执行 public explicit stop 后，新的 play_song 已通过原先的 execution takeover 阶段，但最终 `playid` 因 USB DAC 不在线而失败，仍无法建立新的 CONFIRMED binding/control_target。

因此 pause/resume/next/previous/seek 全矩阵暂不能做有意义的真实播放验收；没有改用 MPD 6600 fallback，也没有用其它 output 冒充 NAS DAC。

## Step 4：HA services 真实验收

### `mpd_server.search`

**PASS。**

使用 query `FIRESTARTER`、preview limit 3：

- total：1
- preview：真实 song id `581c3aa5-e40a-4998-8f4e-42e6bb018365`
- album group source id：`f085a9a3-9e6b-4c52-a884-6b61c5039b20`
- album group song count：1
- Queue revision：search 前 `751`，search 后 `751`

证明 search 不修改 Queue。

### `mpd_server.play_song`

**RECOVERY PATH VERIFIED；最终被 DAC 硬件阻断。**

第一次使用 search 返回的真实 song id，经 HA service 调用时得到 `PLAYBACK_RECONCILIATION_FAILED: UNKNOWN current changed during execution`。随后通过现有 public `POST /api/playback/stop`（带 Idempotency-Key）得到 HTTP 200：business state 正式变为 `STOPPED`、`autoplay=false`、`explicit_stop_generation=1`，Queue revision/507 项 Queue 保持不变。

在这个已明确 Stop 的基线上再次调用同一 public play_song 后，原先的 reconciliation 错误没有再出现，服务端已执行到最终 `playid`；此时返回的新错误为：

`PLAYER_COMMAND_FAILED: Failed to open "USB DAC" (alsa); Failed to open ALSA device "hw:0,0": No such file or directory`

这证明 public stop 已足以收口当前旧 UNBOUND execution；无需新增 takeover/recovery API，也无需修改 MPD-Server verifier。当前失败发生在真实音频输出打开阶段。

### `mpd_server.play_collection`

**INITIAL FAILURE RECORDED；stop 后未重跑。**

在 explicit stop 之前，使用 search 返回的真实 ALBUM source id、`randomize=false` 经 HA service 调用时同样得到 `PLAYBACK_RECONCILIATION_FAILED: UNKNOWN current changed during execution`。失败后 Queue revision 仍 `751`、Queue count 仍 `507`。

在 public stop 已证明能够消除同类 play_song takeover 阻断后，没有在 USB DAC 缺失状态下继续重跑 collection，因为最终播放同样会在 ALSA output 阶段失败，不能形成有效的真实 collection 播放验收。

### 服务端触发条件

当前部署 revision 已包含 2026-10-13 的相关 execution/collection 修复；从 deployed revision 到当前 MPD-Server HEAD，`playback_service.py`、`playback_execution.py`、`mpd_adapter.py` 没有后续提交。因此不是“NAS 使用旧版已知修复前代码”。

现有 `ExecutionSynchronizer` 在执行期间重新采样 actual current；若 `(song_id, song_position)` 与 expected current 不一致，会：

1. 标记 execution 为 UNKNOWN；
2. invalidate execution binding；
3. 抛出 `UNKNOWN current changed during execution`；
4. API 映射为 `502 PLAYBACK_RECONCILIATION_FAILED`。

最初两条 HA service 写路径都落到这一 fail-closed 保护；public explicit stop 后重新 play_song 已越过该保护并执行到 `playid`，因此它是当前遗留 execution 状态的可用正规收口方式，而不是需要修改服务端合同的能力缺口。

## Step 5：unavailable / recovery

**NOT RUN。**

当前真实 DAC 已从 USB 总线消失，播放链本身不可用；没有继续增加 MPD-Server 容器故障注入。

## Step 6：Assist `/api/mcp/assist` tools/list

**NOT RUN。**

本轮优先验证是否需要修改 MPD-Server；确认无需修改后又遇到真实 DAC 缺失，因此没有进入后续 MCP discovery，也没有修改 Qwen。

## Recovery / hardware 判定

原先怀疑的 software GAP 已被进一步真实证据否定。当前 `UNBOUND + 507-item Queue` 可通过现有 public explicit stop 正式收口；stop 后 play_song 已不再报 `UNKNOWN current changed during execution`，而是执行到最终 `playid`。

新的唯一阻断是 NAS 当前没有 USB DAC：

- `/proc/asound/cards`：`--- no soundcards ---`
- `snd_usb_audio` 模块仍已加载
- 当前 USB sysfs 中不存在 DAC
- kernel log 显示 `usb 2-1.4.2: USB disconnect, device number 6`，之后没有重新枚举
- MPD output 仍配置为 `USB DAC` / ALSA / enabled
- MPD status error：`Failed to open ALSA device "hw:0,0": No such file or directory`

因此下一步不需要 MPD-Server design addendum。DAC 重新枚举为 ALSA card 后，直接继续原 B8：重新 play_song / play_collection，建立 CONFIRMED + control_target，再完成标准 controls、unavailable/recovery 与 Assist tools/list。

## 本批边界

- HA `mpd_server` integration 保持已部署、config entry 保持 loaded。
- 没有修改其它真实 HA device entity。
- 没有修改 Qwen production config。
- 没有修改 S3 / Classic firmware。
- 没有修改 MPD-Server code/database schema。
- B9 未开始。
