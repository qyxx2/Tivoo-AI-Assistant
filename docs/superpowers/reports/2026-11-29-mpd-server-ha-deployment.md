# B8 MPD-Server → Home Assistant 真实部署验收报告

日期：2026-11-29

## 结论

**B8 状态：BLOCKED / GAP，不得记为 PASS。**

HA `mpd_server` integration 已成功部署、配置并加载；实体、只读状态、硬件音量和 `mpd_server.search` 均得到真实 NAS 证据。真实写路径在 MPD-Server 当前 `UNBOUND` execution 状态下无法完成：`mpd_server.play_song` 与 `mpd_server.play_collection` 均由现有 MPD-Server public API 返回 `502 PLAYBACK_RECONCILIATION_FAILED: UNKNOWN current changed during execution`。按 implementation plan 的 MPD-Server gap rule，本批在取得可重复证据后停止，不修改 MPD-Server、不进入 B9。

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

realtime WebSocket 在 HA integration 加载时真实连接成功；因为 gap rule 在写路径失败后要求停止，本批没有继续制造新的 realtime mutation 来把这一项冒充完整 PASS。

## Step 3：标准控制真实验收

**GAP / NOT COMPLETED。**

当前 snapshot 没有合法 `playback_observation.control_target`。合同明确要求 resume/seek 不得绕过 target，因此不能在此状态下伪造 resume/seek PASS，也不能改用 MPD 6600 fallback。

本批没有在 gap 已成立后继续执行 pause/resume/next/previous/seek/volume 全矩阵，避免产生无法恢复或无法解释的额外副作用。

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

**GAP。**

使用上面 search 返回的真实 song id，经 HA service 调用。HA 返回 HTTP 500，原始 MPD-Server 错误被保留为：

`PLAYBACK_RECONCILIATION_FAILED: UNKNOWN current changed during execution`

MPD-Server 日志显示该请求已执行 `clear`、多次 `addid`、`playid`，随后在确认阶段返回 HTTP 502。失败后 authoritative business state 未错误提交：Queue revision 仍为 `751`，state 仍为原 `PAUSED / UNBOUND`。

### `mpd_server.play_collection`

**GAP。**

使用 search 返回的真实 ALBUM source id，`randomize=false`，经 HA service 调用。得到与 play_song 相同的服务端失败：

`PLAYBACK_RECONCILIATION_FAILED: UNKNOWN current changed during execution`

失败后 sequence 增加到 45，但业务 playback/Queue 没有被错误提交：Queue revision 仍 `751`、Queue count 仍 `507`、observation 仍 `UNBOUND`。

### 服务端触发条件

当前部署 revision 已包含 2026-10-13 的相关 execution/collection 修复；从 deployed revision 到当前 MPD-Server HEAD，`playback_service.py`、`playback_execution.py`、`mpd_adapter.py` 没有后续提交。因此不是“NAS 使用旧版已知修复前代码”。

现有 `ExecutionSynchronizer` 在执行期间重新采样 actual current；若 `(song_id, song_position)` 与 expected current 不一致，会：

1. 标记 execution 为 UNKNOWN；
2. invalidate execution binding；
3. 抛出 `UNKNOWN current changed during execution`；
4. API 映射为 `502 PLAYBACK_RECONCILIATION_FAILED`。

真实两条 HA service 写路径都稳定落到这一 fail-closed 保护。

## Step 5：unavailable / recovery

**NOT RUN。**

MPD-Server gap rule 已在 Step 4 成立，计划要求停止当前 Batch。没有继续停止容器做额外故障注入。

## Step 6：Assist `/api/mcp/assist` tools/list

**NOT RUN。**

同上，按 gap rule 停止。没有修改 Qwen，也没有进入 B9 allowlist 工作。

## Gap 判定

现有 MPD-Server public API 在真实当前状态：

`business current 与 actual URI 相同 + actual fresh + execution UNBOUND + 507-item business Queue`

下，无法通过 `POST /api/playback/songs/{song_id}/play` 或 `POST /api/playback/collections/play` 完成新的显式接管；两者均 fail-closed 为 502。B8 需要真实 play_song / play_collection 以及随后具有合法 control_target 的 resume/seek，因此该能力缺口直接阻断 B8。

这不是 HA integration 应通过放宽 target、直接 MPD 6600、重复副作用请求或修改 MPD-Server DB 来绕过的问题。根据计划第 7 行 gap rule，下一步应先在 MPD-Server 设计/合同层形成独立 addendum，明确这种持久 UNBOUND + large Queue 状态下的合法 public recovery/takeover 语义，再回来继续 B8。

## 本批边界

- HA `mpd_server` integration 保持已部署、config entry 保持 loaded。
- 没有修改其它真实 HA device entity。
- 没有修改 Qwen production config。
- 没有修改 S3 / Classic firmware。
- 没有修改 MPD-Server code/database schema。
- B9 未开始。
