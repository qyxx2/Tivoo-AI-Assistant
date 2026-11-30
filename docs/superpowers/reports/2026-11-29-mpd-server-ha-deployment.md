# B8 MPD-Server → Home Assistant 真实部署验收报告

日期：2026-11-29

## 结论

**B8：PASS。**

真实 NAS 上已完成 mpd_server Home Assistant integration 的部署、实体/状态对照、标准 media_player controls、search/play_song/play_collection、unavailable/recovery 与 Assist MCP tools/list 验收。

本批真机暴露并修复了两项 HA integration 缺陷：

1. seek 实现使用了不存在于 HA 2026.11 标准 media_player 接口中的 async_media_seek_position()，导致标准 media_seek service 落入基类 NotImplementedError。最小修复为实现 async_media_seek()，原有 control_target 逻辑不变。
2. realtime loop 使用 hass.async_create_task() 注册长期任务，导致 HA startup/shutdown 等待该永久 task。最小修复为 hass.async_create_background_task()；reconnect、refresh、cancel 行为不变。

先前真实环境中的 UNBOUND + 507-item Queue 不需要修改 MPD-Server：现有 public POST /api/playback/stop 可以正式收口旧 execution，随后原 play_song 路径可以重新建立 binding。中途出现的 hw:0,0 ALSA 错误来自 USB DAC 临时物理掉线；DAC 重新枚举后原路径成功。

B9 未开始；Qwen production config、ESP32 firmware、MPD-Server code/database schema 均未修改。

## 部署基线

- branch：feature/mpd-server-ha-integration
- B8 起始 commit：48961c341beae50f443583e96c78feb07c23ba59
- Home Assistant：ghcr.io/home-assistant/home-assistant:2026.11.0
- HA config：/volume1/docker/homeassistant/config
- integration path：/volume1/docker/homeassistant/config/custom_components/mpd_server
- config entry：MPD Server
- host / port：127.0.0.1:18000
- entity：media_player.mpd_server
- MPD-Server image：ghcr.io/qyxx2/mpd-server:sha-50a52b31f4a0d80b2484ebc233698a4e5fc555a6
- MPD-Server OCI revision：50a52b31f4a0d80b2484ebc233698a4e5fc555a6
- MPD：0.23.5
- DAC：SXW-MDL7601-INTCLK_A2，恢复后 ALSA card 0
- final /api/health：status ok、MPD connected、library sync SYNCED

B8 开始前 integration 回归：123 passed, 28 warnings。

## Step 1：部署 integration

**PASS。**

仅部署 custom_components/mpd_server 到真实 HA，并使用 config flow 创建：

- host：127.0.0.1
- port：18000
- name：MPD Server

config entry loaded。没有将 MPD 6600 配置给 HA integration。

真机修复后的 media_player.py / coordinator.py 均按本地 SHA 与 NAS 部署文件 SHA 一致后重启 HA。

## Step 2：实体 / 权威状态 / realtime

**PASS。**

初始真实对照：

- HA entity state 与 MPD-Server playback state 一致。
- title / artist / album / duration 来自同一 authoritative snapshot。
- hardware volume 与 /api/system/hardware-volume 一致。
- 当 authoritative playback_observation 为 UNBOUND 且 position=null 时，HA media_position=None；没有用业务提交态 position 冒充真实 observation。

realtime 真测：

- 直接调用 MPD-Server public play_song，不经过 HA service。
- HA media_player.mpd_server 自动更新到 playing、歌曲和实时 position。
- coordinator 没有 update_interval / 高频 polling。
- realtime invalidate 继续触发 authoritative GET /api/state refresh。

最终实体：

- state：playing
- title：FIRESTARTER
- volume：0.85
- MPD-Server：PLAYING + CONFIRMED + matches_current=true + control_target=true

## UNBOUND 收口验证

此前环境存在长期遗留：

- business state：PAUSED
- actual MPD：paused
- business / actual current URI 相同
- Queue revision：751
- business Queue：507 items
- observation：UNBOUND
- control_target=null

直接 play_song / play_collection 会 fail-closed 为：

PLAYBACK_RECONCILIATION_FAILED: UNKNOWN current changed during execution

没有修改 MPD-Server。使用已有 public POST /api/playback/stop 得到 HTTP 200：

- business state → STOPPED
- autoplay → false
- explicit_stop_generation → 1
- 507-item business Queue 保留

之后重新执行 play_song，原 reconciliation 错误消失并进入最终 playid。当时首次重试仅因 DAC 已从 USB 总线消失而失败：

Failed to open ALSA device "hw:0,0": No such file or directory

确认：

- /proc/asound/cards 当时为空
- snd_usb_audio 模块仍在
- kernel log 有 usb 2-1.4.2: USB disconnect
- USB sysfs 中 DAC 不存在

DAC 后续重新枚举为 2-1.4.2 / SXW-MDL7601-INTCLK_A2 后，同一原始设计无需任何 MPD-Server 代码变化即可成功。

因此该问题不是 MPD-Server software GAP，不需要新增 takeover/recovery API。

## Step 3：标准 media_player controls

**PASS。**

真实 HA media_player.mpd_server：

- pause：HTTP 200，MPD-Server → PAUSED
- resume：HTTP 200，MPD-Server → PLAYING
- seek：HTTP 200，目标 20s，authoritative observation readback 20.842s
- next：HTTP 200，current song 改变
- previous：HTTP 200，恢复原 current song
- volume：85% → 84% → 85%，/api/system/hardware-volume readback 分别为 84 / 85

resume / seek 使用 loopback tcpdump 对 HA→MPD-Server HTTP 请求取证，敏感 token 已遮盖：

- POST /api/playback/resume
  - Idempotency-Key present
  - body 有 target.queue_item_id
  - body 有非空 target.token
- POST /api/playback/seek
  - Idempotency-Key present
  - seconds=20.0
  - body 有同一 occurrence 的 target.queue_item_id
  - body 有非空 target.token

### 真机缺陷：seek 方法名

真实 HA media_seek service 首次返回 500，且 MPD-Server 没有收到 /api/playback/seek。

根因：

- integration 实现 async_media_seek_position()
- HA 2026.11 MediaPlayerEntity 标准接口是 async_media_seek()
- service 落到基类 media_seek() 并抛 NotImplementedError

TDD：

- RED：标准 entity.async_media_seek() 在旧实现失败
- 修复：只将实现方法名改为 async_media_seek
- 原 target refresh / conflict / bounded retry 逻辑不变
- focused：34 passed, 16 warnings
- 真机部署后标准 seek service PASS

## Step 4：HA services

### search

**PASS。**

mpd_server.search：

- FIRESTARTER：total=1，preview song_id 与真实 current song 一致
- 搜索 周杰伦：total=43
- artist group 周杰伦：40 songs
- album group 周杰伦的床边故事：5 songs

search 前后 Queue revision 保持 757 → 757，证明只读无 Queue mutation。

### play_song

**PASS。**

故障注入/restart 后 snapshot 为 PLAYING + UNBOUND + control_target=false。

先使用现有 public stop 收口，再通过真实 HA service：

mpd_server.play_song(song_id=581c3aa5-e40a-4998-8f4e-42e6bb018365)

结果：

- HA service HTTP 200
- status：accepted
- 返回真实 queue_item_id / playback_context_id
- final title：FIRESTARTER
- playback：PLAYING
- observation：CONFIRMED
- matches_current：true
- control_target：present
- Queue revision：762
- Queue count：10

### play_collection

**PASS。**

真实 collection：

- source_type：ALBUM
- name：周杰伦的床边故事
- source_id：66b2c00a-aff4-4de7-b5b1-64bf72074b88
- build member count：5

public collection build 顺序：

1. 89db3926-75d8-4cd1-8202-d4213d1a4007
2. 614f89a9-ab0f-424b-a4ee-a7e058a2c98b
3. a96f2de9-761f-4de9-821e-76ace2993270
4. e99a76f3-5e8c-48f5-9615-48bee1f09906
5. 9df62d21-1cc2-45bf-a70d-0f6064ed267c

randomize=false：

- HA service HTTP 200 / accepted
- Queue 前 5 个 nonnegative items 与 build same order=true
- same set=true
- final observation CONFIRMED / control_target present

randomize=true：

- HA service HTTP 200 / accepted
- Queue 前 5 个 items 与 build same set=true
- same order=false
- 实际顺序发生变化
- final observation CONFIRMED / control_target present

没有在 B8 调用 private random-library helper。

## Step 5：unavailable / recovery

**PASS。**

故障注入仅停止 mpd-server container：

- stop 前：container Up
- stop 后第一次 HA state poll 即 media_player.mpd_server=unavailable
- 重新启动 container
- 第 34 次 250ms poll 自动恢复为 playing，约 8.5s
- 无需 reload config entry / restart HA
- 恢复 state 由 coordinator 自动重新读取

MPD-Server process restart 丢失 runtime binding 后：

- business state 可恢复显示
- observation 按合同为 UNBOUND
- control_target 不被伪造

随后 public stop + HA play_song 可再次建立 CONFIRMED binding。

6600 fallback audit：

- custom_components/mpd_server 无 6600
- 无 MPDClient / python-mpd direct client
- HA integration 只连接 configured HTTP API
- 故障期间 HA 报 transport-layer MPD-Server request failure，而不是退回 MPD 6600

## Step 6：Assist MCP tools/list

**PASS。**

只读调用真实 POST /api/mcp/assist → JSON-RPC tools/list：

- HTTP 200
- 实际 tool count：59
- 以下五个 raw name 均存在且各出现一次：
  - mpd_server__get_playback_context
  - mpd_server__search_music
  - mpd_server__play_song
  - mpd_server__play_collection
  - mpd_server__random_library_play
- missing：0
- duplicate/collision：0

B8 没有修改 Qwen allowlist/config；该工作仍属于 B9。

## 真机缺陷：realtime task lifecycle

HA 重启首次真实暴露：

- startup：Setup timed out for bootstrap waiting on mpd_server_realtime
- shutdown：Task mpd_server_realtime was still running after final writes shutdown stage

根因：

MPDServerCoordinator.async_start() 将生命周期等于 integration 的永久 realtime loop 用 hass.async_create_task() 注册成普通 startup task。

HA 2026.11 的 background-task API用于 integration lifetime task，并具备：

- 不阻塞 startup
- shutdown 自动取消
- async_block_till_done 不等待永久 loop

TDD：

- RED：新增测试要求 realtime loop 通过 async_create_background_task 注册；旧实现 created list 为空，并复现 teardown warning
- 修复：仅一行改为 hass.async_create_background_task()
- focused：2 passed
- full mpd_server suite：124 passed, 28 warnings in 5.45s

真实部署后再连续重启 HA：

- 第二次 restart ready：poll 21 × 250ms 内 HTTP API ready
- 从该 restart marker 起：
  - 无 mpd_server_realtime startup timeout
  - 无 still running after final writes shutdown stage
  - 无 blocking Home Assistant from wrapping up
- 仅剩 custom integration 未经官方认证的常规 warning

## 最终状态

- homeassistant：Up
- mpd-server：Up
- MPD-Server health：ok
- MPD：connected
- library sync：SYNCED
- HA entity：playing / FIRESTARTER
- volume：0.85
- MPD playback：PLAYING
- observation：CONFIRMED
- matches_current：true
- control_target：present

## B8 边界确认

- 未修改 Qwen production config
- 未开始 B9 allowlist
- 未修改 S3 / Classic firmware
- 未修改 MPD-Server code
- 未修改 MPD-Server database schema
- 未操作其它真实 HA device entity
- HA integration 没有 MPD 6600 fallback
- random-library 语义未在 B8 通过私有 helper 模拟

B8 完成。
