# Denon AVR-X1200W 音乐输出接入与音量路由设计

日期：2026-11-30
分支：`feature/denon-avr-integration`
基线：本地 `main@e7e6cf5`

## 1. 目的

将 Home Assistant 中已接入的 Denon AVR-X1200W 作为 MPD/DAC 音乐播放链路的功放端，并把用户对“播放/切歌”和“音量”的语音意图收口成确定性行为。

目标不是让 Denon 取代 MPD-Server。MPD-Server 继续保持歌曲、Queue、播放、AutoPlay 和 DAC 输出的唯一业务权威；Denon 只负责真实听音链路的电源、输入源、声场和功放音量。

用户要求的核心行为：

1. 用户发起点歌、切歌或恢复播放时，HA 只在这次显式音乐动作开始时读取一次 Denon 状态。
2. 如果 Denon 已经是 `on + CBL/SAT + DIRECT`，不做任何功放操作，直接执行 MPD 动作。
3. 否则用最小必要动作准备功放：必要时开机；若 source 已是 `CBL/SAT` 只补缺失的 `DIRECT`，若需要切到 `CBL/SAT` 则切换后显式再设一次 `DIRECT`；完成后才执行 MPD mutation。
4. 不做周期轮询、不在每个 AutoPlay 自然换曲时检查、不在正常服务调用后反复读状态；只有新显式音乐动作或异常路径才允许重新读取。
5. 普通“音量调大/调小”在 Denon 已开机时控制 Denon；Denon 明确关闭时控制 Tivoo 本体。
6. 明确说“功放/天龙/音响音量”时只控制 Denon；明确说“Tivoo/本体音量”时只控制 Tivoo。
7. 普通相对听音音量默认步进为 5%；用户明确说百分比时保留该幅度。Denon 基于本次已读取的 `volume_level` 计算目标值并只调用一次 `volume_set`。
8. HA 本地识别和 Qwen/MCP 必须进入同一套确定性音量路由，不能分别猜目标设备。
9. 播放、功放准备或音量动作失败时，不能只写日志；必须给用户短而明确的语音反馈，并让 Tivoo 显示现有 `error` 警告动画。

## 2. 已确认的真实基线

### 2.1 Denon Home Assistant 实体

NAS 上真实实体：

```text
media_player.ke_ting_denon_avr_x1200w
```

集成：

```text
platform = denonavr
model    = AVR-X1200W
```

实机状态读取已确认可以返回：

- `state`；
- `volume_level`；
- `is_volume_muted`；
- `source`；
- `sound_mode`；
- `dynamic_eq`；
- availability。

一次真实读取样本为：

```text
state      = on
source     = CBL/SAT
sound_mode = DIRECT
volume     = 0.45
mute       = false
```

该样本只证明状态读回有效，不作为固定运行时状态。

### 2.2 Denon 已确认可调用能力

该实体当前 `supported_features=69004`，真实暴露并适用于本设计的标准 HA 能力包括：

```text
media_player.turn_on
media_player.turn_off
media_player.volume_set
media_player.volume_up
media_player.volume_down
media_player.volume_mute
media_player.select_source
media_player.select_sound_mode
```

当前 `source_list` 已确认包含 `CBL/SAT`，`sound_mode_list` 已确认包含 `DIRECT`。

Denon 集成底层实际使用 Telnet 或 HTTP 执行 power/source/sound-mode 命令；本项目不直接调用 denonavr Python 库或私有协议，只通过 HA 标准实体服务控制。

### 2.3 现有 MPD/HA 边界

当前 `main` 已有：

```text
media_player.mpd_server
mpd_server__play_song
mpd_server__play_collection
mpd_server__random_library_play
```

以及 Tivoo 本地快速路径：

```text
下一首 / 上一首 / 暂停 / 继续播放
    -> standard media_player service
    -> media_player.mpd_server
```

Qwen 复杂点歌路径：

```text
Qwen
 -> HA Assist MCP
 -> mpd_server LLM Tool
 -> MPD-Server public API
```

现有 MPD-Server HA 设计已经冻结“MPD-Server 是唯一音乐业务控制权威”，本分支不得破坏。

### 2.4 当前音量工具事实

Qwen Frontend MCP 当前真实启用了：

```text
media_player__HassSetVolume
media_player__HassSetVolumeRelative
tivoo__SetVolume
```

它们同时存在时，“音量调小一点”可能由模型直接选择错误设备，因此仅靠 prompt 不足以形成可靠路由。

Frontend MCP 配置已确认支持逐工具：

```text
enabled
timeoutMs
maxResultBytes
maxCallsPerTurn
```

所以可以在 Qwen 这一条工具表面上禁用原始歧义工具，而不删除 HA 自身服务。

## 3. 非目标

本分支首版明确不做：

- 不修改 MPD-Server 后端；
- 不让 Denon 成为歌曲/Queue/AutoPlay 权威；
- 不直接连接 MPD 6600；
- 除用户明确表达“停止音乐/停止播放”等 stop 意图外，不因播放失败、队列结束、普通暂停或会话结束自动关功放；
- 不在 MPD-Server AutoPlay 自然进入下一首时检查 Denon；
- 不做 Denon 周期健康轮询；
- 不因 source/mode 状态变化自动强制抢回 `CBL/SAT`；
- 不把 MPD/DAC 硬件音量与 Denon 主音量绑定同步；
- 不使用小爱红外作为 Denon 主控制路径；
- 不扩大到 Zone2、Audyssey 参数自动切换、Dynamic EQ 策略或 mute 语义重构；
- 不为 Tivoo 音量增加新的硬件读回协议。

## 4. 方案比较与选择

### 方案 A：把 Denon 控制放进 MPD-Server 后端

优点是所有播放 mutation 在一个服务端内统一。

缺点是 MPD-Server 必须知道 HA/Denon，破坏目前“MPD-Server 只负责音乐业务与 MPD/DAC”的边界，也会把家庭环境设备耦合进通用音乐后端。

**不采用。**

### 方案 B：让本地识别和 Qwen 各自判断功放状态并调用 Denon

改动看起来最少。

问题是会出现两套状态判断、两套失败处理和两套音量语义；Qwen 还可能直接使用通用 media_player 音量工具绕过规则。

**不采用。**

### 方案 C：HA 内建立确定性输出控制边界

分成两个职责明确的 HA 侧组件：

1. MPD HA integration 内的 **Denon Playback Guard**：只负责显式音乐 mutation 前准备功放。
2. Tivoo integration 内的 **Listening Volume Router**：只负责语音音量目标选择。

本地识别和 Qwen/MCP 都只进入这些确定性入口，不自行判断设备。

B9.1 进一步冻结：旧 `TivooSetVolume` custom sentence 只允许保留显式点名 Tivoo/本体/小电视的规则；未点名设备的复杂音量表达在 strict matcher 未命中时必须继续进入 Qwen，再由专用 Listening Volume Tool + Router 选目标。

**采用方案 C。**

原因：改动集中、MPD-Server 零修改、现有本地/LLM 路径都能复用，而且避免创建新的独立 HA integration 或第二套设备权威。

## 5. 总体架构

```text
                       ┌────────────────────┐
语音点歌/切歌 ────────>│ Home Assistant     │
                       │                    │
本地快速命令 ─────────>│ mpd_server         │
Qwen MPD Tool ────────>│ mutation boundary  │
                       └─────────┬──────────┘
                                 │
                          Denon Playback Guard
                                 │
                       read HA state once
                                 │
                  ┌──────────────┴──────────────┐
                  │                             │
        already ready                     needs prepare
     ON+CBL/SAT+DIRECT              ON / source / mode mismatch
                  │                             │
                  │                    HA media_player services
                  │                             │
                  └──────────────┬──────────────┘
                                 │
                         MPD-Server mutation
                                 │
                                DAC
                                 │
                              Denon AVR
```

音量是另一条独立路由：

```text
                    generic volume utterance
                              │
               ┌──────────────┴──────────────┐
               │ Listening Volume Router     │
               └──────────────┬──────────────┘
                              │
             explicit target? │
              ┌───────────────┼────────────────┐
              │               │                │
           Tivoo          Receiver           auto
              │               │                │
              │               │       read Denon state once
              │               │          ┌─────┴─────┐
              │               │         ON          OFF
              │               │          │            │
              v               v          v            v
        tivoo.set_volume    Denon      Denon        Tivoo
```

## 6. Denon Playback Guard

### 6.1 固定目标

首版是当前家庭环境的专用接入，不新增通用 Receiver 配置 UI。

集中定义三个部署常量：

```text
DENON_ENTITY_ID       = media_player.ke_ting_denon_avr_x1200w
DENON_MUSIC_SOURCE    = CBL/SAT
DENON_MUSIC_SOUND_MODE= DIRECT
```

这些值只允许在一个模块内定义，测试可以覆盖；其它代码不得散落硬编码。

### 6.2 哪些动作触发 Guard

只在 **HA 主动发起的显式播放 mutation** 前触发：

- 单曲点播；
- collection 播放；
- 全曲库随机起播；
- 下一首；
- 上一首；
- 继续/恢复播放。

不触发：

- 搜索；
- 查询当前歌曲/Queue；
- pause；
- seek；
- MPD-Server AutoPlay 自然推进；
- 仅状态刷新；
- Tivoo TTS/提示音播放。

这样不会在歌曲正常连续播放时周期检查功放。

### 6.3 一次读取原则

每次显式 mutation 开始：

```python
state = hass.states.get(DENON_ENTITY_ID)
```

正常路径只读取这一次。

若：

```text
state == on
source == CBL/SAT
sound_mode == DIRECT
```

立即返回 ready，不发送任何 Denon 服务。

若 `state == on`，但 source 或 sound mode 不匹配：

- `source == CBL/SAT` 且 `sound_mode != DIRECT` -> 只调用一次 `media_player.select_sound_mode(DIRECT)`；
- `source != CBL/SAT` -> 先调用一次 `media_player.select_source(CBL/SAT)`，随后**无条件**再调用一次 `media_player.select_sound_mode(DIRECT)`；
- 成功返回后不再次读取确认。

不能在 source 切换前根据旧输入源的 `sound_mode` 决定是否省略第二步。X1200W 会按输入源记忆 sound mode，切到 `CBL/SAT` 后可能恢复该输入源上一次使用的模式。因此，只要发生 source 切换，就必须在其后显式设一次 `DIRECT`。这样仍然满足“正常路径只读一次状态”，只是避免把切换前的 mode 当成切换后的事实。

### 6.4 功放关闭时

如果状态明确是 `off`：

1. **先注册**一次性 Denon `state_changed -> on` waiter；
2. 再调用 `media_player.turn_on`；
3. 不轮询，等待前一步已经注册好的 waiter；
4. 到达 `on` 后直接设置 `CBL/SAT`；
5. 随后直接设置 `DIRECT`；
6. 不再做正常状态 readback；
7. 清理 waiter，然后执行 MPD mutation。

waiter 必须先于 `turn_on` 注册，避免 HA service 返回前实体已经变成 `on`，导致后注册 listener 错过事件并产生假超时。超时、service 异常和任务取消时也必须清理 listener，但不增加轮询或重试。

因为关机前的 source/mode 属性不能作为开机后的可靠状态依据，所以从 off 唤醒后直接设置两个目标值，比再次读取并分支更简单、更确定。

等待必须有有限超时。具体秒数在实施计划阶段通过一次 X1200W 实机开机测试确定；MCP tool timeout 必须大于该开机等待预算。

### 6.5 unavailable / unknown

`unavailable`、`unknown`、实体缺失都不是 `off`。

不能猜成功率，也不能把它当作“功放没开”继续播放。

处理：

```text
receiver state not trustworthy
 -> abort this explicit MPD mutation
 -> return receiver_unavailable
```

避免 MPD 已经开始走进度但实际输出链路不可确认。

### 6.6 异常时才允许二次读取

以下情况允许额外读一次当前 Denon state 用于错误归因：

- turn_on 服务报错；
- 等待开机超时；
- select_source 报错；
- select_sound_mode 报错。

这个异常 readback 只用于返回真实错误上下文，不进入无限重试或轮询。

首版不做自动第二次 service 重试。

### 6.7 MPD mutation 与回滚

顺序必须是：

```text
prepare Denon
   -> success
   -> MPD mutation
```

功放准备失败时不得执行 MPD mutation。

若功放已准备好，但后续 MPD mutation 失败：

- 返回 MPD 错误；
- 不回滚 Denon 电源/source/mode；
- 不自动关功放。

这避免为了一个播放失败制造第二组设备状态变化。

## 7. MPD HA integration 接入点

目标是保证所有现有显式音乐入口不会绕过 Guard，同时不污染 MPD-Server Client。

建议新增：

```text
homeassistant/custom_components/mpd_server/receiver.py
```

职责仅包括 Denon Playback Guard。

### 7.1 standard media_player

在下列实体方法处理显式播放动作时调用 Guard：

```text
MPDServerMediaPlayer.async_media_play
MPDServerMediaPlayer.async_media_next_track
MPDServerMediaPlayer.async_media_previous_track
```

其中 `async_media_play` 有一个特殊顺序要求：Guard 必须位于当前“已经是 PLAYING 就直接 return”的 early-return **之前**。用户明确说“继续播放/恢复播放”时，即使 MPD 当前仍显示 PLAYING，也可能已经有人手动关掉 Denon 或切走输入源；此时仍要先恢复功放链路，再决定 MPD 是否真的需要发送 resume mutation。

因此：

```text
async_media_play
 -> prepare Denon
 -> MPD already PLAYING ? return success
 -> otherwise existing resume logic
```

`next` / `previous` 则保持“prepare Denon -> MPD mutation”。

不在：

```text
pause
seek
set MPD hardware volume
```

里调用。

这样 Tivoo 现有“下一首/上一首/继续播放”本地快速路径无需复制 Denon 判断。

### 7.2 play_song / play_collection / random_library

现有服务 helper 不能直接在所有前置步骤之前开功放。

顺序应保持：

单曲：

```text
validate song_id
 -> prepare Denon
 -> client.async_play_song
```

collection：

```text
normalize args
 -> build_collection preflight
 -> no_match: return, do not turn on Denon
 -> prepare Denon
 -> client.async_play_collection
```

全曲库随机：

```text
list songs
 -> choose real available song
 -> no candidate: return, do not turn on Denon
 -> prepare Denon
 -> client.async_start_track
```

因此“搜索不到/collection 为空”不会无意义打开功放。

HA service 和 MPD LLM Tool 必须复用同一个带 Guard 的 mutation helper，不能一个有 Guard、另一个直接调用 client。

### 7.3 Context

能取得 HA `Context` 的调用链必须继续传递同一 Context 到 Denon service 和 MPD service/mutation 的 HA 侧记录。

这样 Control Center 现有基于真实 `EVENT_CALL_SERVICE` 的工具记录仍然可以证明：

```text
用户动作
 -> Denon prepare
 -> MPD mutation
```

而不是从文本猜测发生了什么。


### 7.4 显式停止音乐

普通 `pause` 仍只改变 MPD 播放状态，不触发 Playback Guard，也不关闭 Denon。只有明确 stop 语义（例如“停止播放音乐”“停止音乐”“停止播放”“别放了”“别播了”）使用共享确定性动作：

```text
media_player.media_pause(media_player.mpd_server)
 -> success
 -> read Denon state once
 -> on: media_player.turn_off once
 -> off: no-op
 -> unknown/unavailable/missing: receiver_unavailable
```

stop 不清 Queue、不改变 AutoPlay、不调用 `turn_on`、不切 source/mode、不 retry、不 rollback。pause service 失败时立即返回，绝不继续关功放。Denon `turn_off` 失败映射为 `receiver_power_off_failed`。

Qwen 使用专用 `tivoo__StopListeningMusic` Tool 调用同一 helper；模型不得自行编排 `HassMediaPause + Denon turn_off`。本地 matcher 必须把明确 stop 与“暂停/暂停播放”区分开，“停一下”保持 fallback，不做模糊 stop。

## 8. Listening Volume Router

建议新增：

```text
homeassistant/custom_components/tivoo/local_volume.py
```

或同职责等价模块。

它是用户语音“听音音量”的唯一设备选择器。

### 8.1 目标类型

统一使用：

```text
target = auto | receiver | tivoo
```

### 8.2 auto 路由

每条音量命令只读一次 Denon 当前 state：

```text
Denon == on  -> receiver
Denon == off -> tivoo
```

`unknown/unavailable/missing` 不得当作 off。

此时返回状态不可确认错误，不偷偷改 Tivoo 音量。

原因：当 Denon 实际开着但 HA 短暂 unavailable 时，把“音量调小”错误执行到 Tivoo 比明确失败更糟。

### 8.3 explicit receiver

用户明确说：

- 功放音量；
- 天龙音量；
- 音响音量；

则 `target=receiver`。

行为：

```text
receiver on  -> 执行
receiver off -> 返回 receiver_off，不为音量命令自动开机
unknown      -> 返回状态错误
```

只有播放/切歌动作可以因为播放需要自动开 Denon。

### 8.4 explicit Tivoo

用户明确说：

- Tivoo 音量；
- Tivoo 本体音量；
- 本体声音；

则 `target=tivoo`。

不读取 Denon，直接控制 Tivoo。

### 8.5 Denon 相对音量

Listening Volume Router 的 relative receiver 使用本次目标选择时已经读取到的同一个 Denon `State`，从 `volume_level` 计算目标值：

```text
amount_percent omitted -> 5
up   -> clamp(volume_level + amount_percent / 100, 0.0, 1.0)
down -> clamp(volume_level - amount_percent / 100, 0.0, 1.0)
     -> exactly one media_player.volume_set
```

不得为了相对调整再次读取 Denon state，也不得循环调用 `volume_up/down`。`volume_level` 缺失、bool、非数字或超出 `0.0..1.0` 时返回 `receiver_volume_unknown`，不猜基线、不 fallback Tivoo。

### 8.6 Denon 绝对音量

明确百分比时：

```text
0..100 -> HA volume_level 0.0..1.0
         -> media_player.volume_set
```

### 8.7 Tivoo 绝对音量

继续调用现有：

```text
tivoo.set_volume(volume=0..100)
```

成功后更新 HA 运行时缓存：

```text
last_tivoo_volume_percent
```

这个缓存的写入点必须放在现有 `tivoo.set_volume` **真实 service 成功边界**，而不是只由 Listening Volume Router 自己维护。这样 Control Center、HA 自动化、直接 service 调用以及新的 Router 只要最终走同一个 `tivoo.set_volume`，都会更新同一份 last-successful value，不会出现外部已经把 Tivoo 调到 20%，Router 仍拿旧缓存 50% 做相对步进的问题。

### 8.8 Tivoo 相对音量

Tivoo 当前没有真实可读 volume entity，因此首版不伪造硬件读回。

使用用户已经确认的策略：

```text
last successful Tivoo set_volume
 -> +/- amount_percent（未提供时默认 5）
 -> clamp 0..100
 -> tivoo.set_volume
 -> success 后更新 cache
```

`amount_percent` 只允许 `1..100`。用户只说“大一点/小一点”时使用默认 5；明确说“10%”时必须保留 10，不能拆成多次工具调用。

运行时缓存不假装是设备权威。HA 重启后如果没有已知 last volume：

- 绝对设置仍可执行并建立基线；
- 相对 Tivoo 音量返回 `tivoo_volume_unknown`；
- 不猜 50% 等默认值。

## 9. HA 本地识别

### 9.1 路由位置

当前 Tivoo 本地路径是：

```text
music quick route
 -> sentence triggers
 -> HA local intents
 -> Qwen fallback
```

增加严格 volume quick route：

```text
music quick route
 -> volume quick route
 -> sentence triggers
 -> HA local intents
 -> Qwen fallback
```

music 和 volume 规则必须互不重叠。

### 9.2 本地支持范围

首版只匹配确定性强的短句，避免重新实现自然语言模型。

generic/auto 示例：

```text
音量调小一点
音量小一点
声音小一点
小声一点
音量调大一点
音量大一点
声音大一点
大声一点
音量调到 40%
声音调到 40%
```

explicit receiver 示例：

```text
功放音量调小一点
天龙音量调大一点
音响音量调到 40%
```

explicit Tivoo 示例：

```text
Tivoo 音量调小一点
Tivoo 本体音量调到 40%
本体声音大一点
```

只做空白、末尾标点和简单百分号规范化；复杂语义继续交给 Qwen。

### 9.3 本地命中行为

本地 matcher 只解析：

```text
operation = relative_up | relative_down | absolute
target    = auto | receiver | tivoo
value     = optional percent
```

真正设备状态判断全部进入 Listening Volume Router。

matcher 本身不得直接调用 Denon/Tivoo 服务。

## 10. Qwen / MCP 音量工具

### 10.1 新增专用工具

Tivoo LLM integration 提供两个语义工具：

```text
tivoo__AdjustListeningVolume
  direction = up | down
  target    = auto | receiver | tivoo

tivoo__SetListeningVolume
  volume    = 0..100
  target    = auto | receiver | tivoo
```

Qwen 只负责从自然语言提取：

- 相对还是绝对；
- 用户是否明确指定设备。

Qwen 不读取 Denon state，不决定 auto 最终设备。

### 10.2 禁用歧义的原始 Qwen 工具

当前 Frontend MCP 配置支持逐工具 `enabled`，因此在 **Qwen frontend 的有效工具表面** 禁用：

```text
media_player__HassSetVolume
media_player__HassSetVolumeRelative
tivoo__SetVolume
```

这些 HA 服务/工具实现本身不删除：

- Dashboard/HA 内部仍可使用；
- Control Center 仍可直接使用 Tivoo service；
- 只是 Qwen 不再能绕过 Listening Volume Router。

新增两个专用 listening-volume tool 后在 Frontend MCP 配置中显式 enable。

### 10.3 Tool description 约束

专用工具 description 明确：

- 未点名设备 -> `target=auto`；
- “功放/天龙/音响” -> `receiver`；
- “Tivoo/本体” -> `tivoo`；
- 不要求模型先调用 `GetLiveContext` 查询功放；
- 不允许模型通过其它 media_player 音量工具复制同一动作。

这样减少一次不必要的 MCP 状态查询，并把设备选择权留在 HA。

## 11. Qwen / MCP 播放工具

现有 MPD tools 保持语义不变：

```text
mpd_server__play_song
mpd_server__play_collection
mpd_server__random_library_play
```

Denon 准备属于它们内部 HA mutation boundary，不新增“先开功放”MCP tool。

Qwen 不应执行：

```text
GetLiveContext
 -> turn_on Denon
 -> select source
 -> select sound mode
 -> MPD play
```

否则又把状态机复制回模型。

Qwen 只调用“播放”动作，HA 保证输出链路准备。

对于标准：

```text
media_player__HassMediaNext
media_player__HassMediaPrevious
media_player__HassMediaUnpause
```

只要目标是 `media_player.mpd_server`，其实体方法本身会经过同一 Guard。

## 12. MCP timeout

当前 Qwen Frontend MCP 常用 tool timeout 为 10 秒。

功放已开并处于正确输入时，Guard 基本只增加一次内存 state read，不应显著增加调用时间。

功放关闭时，需要等待真实开机事件，因此实施时必须：

1. 实测 X1200W 从 HA `turn_on` 到实体 `on` 的典型/上界时间；
2. 设定有限 power-on timeout；
3. 将相关 mutation tool 的 frontend `timeoutMs` 调整到大于完整开机路径预算。

至少核对：

```text
mpd_server__play_song
mpd_server__play_collection
mpd_server__random_library_play
media_player__HassMediaNext
media_player__HassMediaPrevious
media_player__HassMediaUnpause
tivoo__AdjustListeningVolume
tivoo__SetListeningVolume
```

不为了极小概率异常设置过长超时；以真实 X1200W 测量结果决定。

## 13. 并发与重复动作

首版只需要轻量串行化 Denon prepare，避免两个并发播放命令同时执行 `turn_on/source/mode`。

可以在 Denon Playback Guard 内使用一个进程内 `asyncio.Lock`。

每个用户显式音乐动作仍然是独立 mutation：

- 连续说两次“下一首”仍应最终执行两次 next；
- lock 只串行化功放准备部分，不合并用户的 MPD mutation；
- 不做复杂去重或全局事务系统。

## 14. 错误语义

### 14.1 功放准备失败

```text
receiver_unavailable
receiver_power_on_timeout
receiver_source_failed
receiver_sound_mode_failed
```

任一发生：

- 不执行本次 MPD mutation；
- 不 fallback 红外；
- 不 fallback 到 Tivoo 播放音乐；
- 向本地/Qwen 返回明确失败。

### 14.2 音量失败

receiver target：

- Denon off -> `receiver_off`；
- unavailable -> `receiver_unavailable`；
- service error -> 返回错误；
- 不 fallback Tivoo。

auto target：

- Denon on -> receiver；
- Denon off -> Tivoo；
- unavailable/unknown -> 返回错误，不猜。

Tivoo relative：

- 无 last volume -> `tivoo_volume_unknown`；
- 提示用户可直接指定绝对音量；
- 不猜默认百分比。

### 14.3 MPD mutation 失败

Denon 已准备后 MPD 失败：

- 保留当前 Denon 状态；
- 返回 MPD 原始业务错误；
- 不做功放回滚。

### 14.4 用户可感知的故障反馈

首版必须把业务失败反馈给用户，不能只落日志或 Control Center。HA 内部统一使用稳定的业务失败事实，例如 `code + user_message`；本地路径可直接消费这个结构，跨 MCP 边界时则转换成稳定、安全的错误文本，不假设 Frontend MCP 会原样保留自定义 JSON error schema。

#### 语音反馈

Guard / Listening Volume Router 内部应产生稳定错误码与短 `user_message`。用户语音只说对当前动作有用的原因，不朗读异常栈、entity id、HTTP 状态或内部错误文本。首版固定语义建议：

```text
receiver_unavailable      -> “功放暂时无法连接”
receiver_power_on_timeout -> “功放没有成功开机”
receiver_source_failed    -> “功放输入切换失败”
receiver_sound_mode_failed-> “功放模式切换失败”
receiver_off              -> “功放现在是关闭的”
receiver_volume_unknown    -> “功放当前音量无法读取”
receiver_power_off_failed  -> “功放关闭失败”
tivoo_volume_unknown      -> “我不知道当前本体音量，请直接说调到多少”
MPD no_match              -> “没有找到可播放的内容”
MPD mutation failed       -> “播放失败，请稍后再试”
```

具体内部 MPD 错误仍保留在日志/Control Center；只有确实能形成稳定用户语义的错误才映射成更具体的播报。

本地 quick route 不再把这些失败统一降级为一个无信息的 `failure` 提示音：它直接读取内部业务失败的 `user_message`，调用现有 `_async_run_local_tts(turn, speech)`，复用当前 HA TTS-only Pipeline -> `TTS_PLAY` -> S3 HTTP 拉取/播放链路。

Qwen/MCP 路径不要求 MCP 透传结构化 `code + user_message`。HA Tool 在 MCP 边界把已知业务失败格式化为稳定、安全、可供模型理解的文本，例如：

```text
receiver_unavailable: 功放暂时无法连接
receiver_power_on_timeout: 功放没有成功开机
```

Frontend MCP 可以继续按现有机制把远端 Tool error 包装成 `tool.call status=failed`；只要求其 `result` 中保留这段安全业务语义供 Qwen 生成最终回复。Qwen 应忠实表达该失败，不自行编造“已经恢复”“正在重试”等不存在的动作。内部异常栈和原始 service exception 不进入这个文本。

这个边界是刻意设计的：当前 Frontend MCP 对远端 Tool error 有自己的错误包装，不能把“自定义 JSON error schema 原样穿透”当作合同。

#### 已确认的现有播放接口

本设计不新增错误语音播放器，复用两条已经存在的链路：

```text
HA 本地命中失败
 -> _async_run_local_tts(turn, user_message)
 -> PipelineStage.TTS only
 -> TtsResourceManager
 -> Esp32ConnectionAdapter.async_send_tts_play(...)
 -> S3 HTTP 拉取并播放

Qwen/MCP Tool 失败
 -> tool.call status=failed + result
 -> Gateway 保持本轮继续生成最终回复
 -> 现有 Qwen PCM 输出 / TTS_PLAY
 -> S3 播放
```

当前代码已有对应自动化测试：本地 TTS-only 路径验证指定 `tts_input` 进入现有 Tivoo TTS owner；Qwen realtime 路径验证普通 MCP Tool 失败后不会当成 transport failure 提前终止，而会继续产生最终错误总结音频。后续本分支只需要新增 Denon/MPD 错误分类与接线，不重新设计音频传输协议。

#### Tivoo 显示反馈

复用现有 `error` 16×16 警告动画，不新画一套 Denon 专用动画。业务失败一旦确认：

```text
clear TOOLUSE / THINKING
 -> show error preset for the current voice generation
 -> speak the short failure message
 -> speech terminal 后结束该 failure display
```

显示失败必须由真实业务失败事件触发，而不是从 Qwen 最终说了什么文字来猜，也不依赖解析 MCP `result` 的具体文本格式。Qwen 路径只需观察“本分支相关的 MPD 播放工具或 listening-volume 工具出现 `tool.call status=failed`”即可触发 error display；不把所有其它 MCP 工具故障都纳入本分支。本地路径直接从 guarded action 的结构化失败触发。实现时可以在现有 display state arbiter 中增加一个会话级 `ERROR`/等价高优先级 intent，优先级至少高于 `SPEAKING`/`TOOLUSE`，从而保证播放失败语音期间不会又被普通 `music` speaking 动画覆盖。

如果失败语音本身无法合成或播放，仍保留 `error` 动画一个短固定时长后回到 idle，使“无声失败”至少有可见反馈。这里不增加复杂重试。

### 14.5 成功路径不增加多余反馈

正常点歌、next/previous、恢复播放和音量调整继续沿用现有成功反馈策略；本分支不为了和失败对称而强制增加“功放已打开”“输入已切换”等逐步播报。只有最终动作失败才给明确故障反馈，避免正常播放被额外语音打断。

## 15. 权威边界

### 15.1 MPD-Server

继续唯一负责：

- Library；
- Search；
- Queue；
- Playback；
- AutoPlay；
- History；
- DAC output；
- MPD hardware volume；
- recovery/reconciliation。

### 15.2 Denon HA entity

负责真实功放状态与控制：

- power；
- source；
- sound mode；
- receiver volume。

HA 不自己推演 Denon 最终属性，只消费 entity state 和 service result。

### 15.3 Tivoo integration

负责：

- 本地语音严格 matcher；
- Listening Volume Router；
- Tivoo last successful volume runtime cache；
- listening-volume LLM tools；
- 将稳定业务失败码映射为短语音反馈，并驱动当前会话的 Tivoo `error` 显示。

### 15.4 Qwen

只负责自然语言语义：

- 点什么歌；
- 是否 next/previous；
- 音量 up/down/absolute；
- 用户是否显式指定 receiver/Tivoo。

Qwen 不拥有：

- Denon state machine；
- receiver auto target decision；
- MPD Queue；
- Tivoo last volume。

## 16. 预期文件范围

设计预计后续实现主要落在：

```text
homeassistant/custom_components/mpd_server/
├─ receiver.py                 # 新增 Denon Playback Guard
├─ media_player.py             # play/next/previous 接 Guard
├─ services.py                 # play mutation 接 Guard
├─ llm.py                      # 复用 guarded mutation，不自己做 Denon 判断
└─ __init__.py                 # runtime wiring

homeassistant/custom_components/tivoo/
├─ local_volume.py             # 新增 matcher + Listening Volume Router
├─ assist_satellite.py         # volume quick route + 业务失败语音/显示反馈
├─ display_state.py            # 复用 error preset，加入会话级失败显示优先级
├─ llm.py                      # 新增两个 listening-volume Tool
├─ services.py / runtime       # 在 tivoo.set_volume 成功边界保存 last volume
└─ const.py                    # 必要常量

Qwen frontend MCP configuration
└─ enable dedicated volume tools
   disable ambiguous raw volume tools
   adjust relevant timeouts after real power-on measurement
```

具体文件名可在实施计划阶段根据现有模块职责微调，但不得把逻辑重新分散回本地/Qwen 两套实现。

## 17. 测试与验收边界

后续实现至少覆盖以下合同。

### 17.1 Denon ready

给定：

```text
on + CBL/SAT + DIRECT
```

一次点歌/next：

- 只读一次状态；
- 不调用任何 Denon service；
- MPD mutation 执行一次。

### 17.2 Denon on 但 source/mode 错

- `source == CBL/SAT` 时只补缺失的 `DIRECT`；
- `source != CBL/SAT` 时先切 source，再无条件设置一次 `DIRECT`；
- 不 turn_on；
- 正常路径不二次 readback；
- 准备成功后才执行 MPD mutation。

### 17.3 Denon off

- 先注册一次性 `state_changed -> on` waiter，再 turn_on；
- turn_on 一次；
- 通过已注册 waiter 等待 on，不轮询且不能漏掉快速 on 事件；
- 设置 CBL/SAT；
- 设置 DIRECT；
- 成功/失败/取消路径都清理 listener；
- 然后执行 MPD mutation。

### 17.4 显式恢复但 MPD 已是 PLAYING

给定 MPD authoritative state 已是 `PLAYING`，但 Denon 为 off 或 source/mode 不正确：

- 用户显式调用 `media_play` / “继续播放”时仍先执行 Guard；
- Guard 成功后，MPD 侧可以因为已经 `PLAYING` 而不发送 resume mutation；
- 不能因为 `async_media_play` 的 early-return 跳过 Denon 准备。

### 17.5 Denon unavailable

- 不执行 MPD mutation；
- 不控制 Tivoo 代替；
- 返回 receiver error。

### 17.6 no-match 点歌

collection/search preflight 无结果：

- 不开 Denon；
- 不切 source/mode；
- 返回 no_match。

### 17.7 AutoPlay

MPD-Server 自动从当前歌曲进入下一首：

- 不因为 passive state update 触发 Denon check；
- 不产生额外 receiver service。

### 17.8 generic volume

Denon on：

```text
“音量调小一点”
 -> Denon current volume_level - 0.05
 -> one volume_set
 -> Tivoo untouched
```

Denon off：

```text
“音量调小一点”
 -> Tivoo relative -5
 -> Denon untouched
```

### 17.9 explicit target

```text
“Tivoo 音量调小一点”
 -> Tivoo，无 Denon state read

“功放音量调小一点”
 -> Denon only
 -> Denon off 时不自动开机
```

### 17.10 Qwen tools

Qwen frontend 的有效工具列表：

- 新专用 listening-volume tools 为 enabled；
- `media_player__HassSetVolume` 为 disabled；
- `media_player__HassSetVolumeRelative` 为 disabled；
- `tivoo__SetVolume` 为 disabled。

并验证复杂口语最终仍只调用一个专用 volume tool。

### 17.11 故障反馈

至少验证：

- Denon unavailable / power-on timeout / source failure / sound-mode failure 都有对应短语音；
- MPD mutation 失败有播放失败语音，且不误报成功；
- `tivoo_volume_unknown` 会要求用户直接指定绝对音量；
- 本地 quick route 的业务失败不再只有笼统 failure 提示音；
- Qwen tool failure 在 MCP 边界使用稳定安全文本，不依赖自定义 JSON error schema 原样透传；
- Frontend MCP 包装为 `tool.call status=failed` 后，Qwen 仍能继续产生最终失败语音，不编造重试/恢复；
- 上述失败期间 Tivoo 显示现有 `error` 动画，且不会被普通 `music`/`tooluse` 动画立即覆盖；
- 若失败 TTS 本身不可用，仍有短时 `error` 可见反馈；
- 成功路径不新增逐步“功放已打开/已切输入”播报。

### 17.12 非回归

必须证明：

- MPD-Server 后端无修改；
- MPD Queue/AutoPlay 语义不变；
- MPD hardware volume 仍可通过原有 HA 实体/内部路径使用；
- Tivoo TTS/提示音音量服务仍存在；
- Control Center 仍以真实 HA service facts 记录工具调用；
- Guard/续聊/TTS 主生命周期不受影响；新增 failure display 只在真实业务失败时短暂取得显示优先级；
- `feature/tivoo-autonomous-workflows` 分支内容不被本分支修改或依赖。

## 18. 实施前必须做的真实验证

这些不是设计假设，后续实现开始前应先做最小实机探测：

1. X1200W standby 后 `media_player.turn_on` 是否稳定唤醒；
2. turn_on 到 entity `state=on` 的真实时间；
3. 刚进入 on 后立即 `select_source(CBL/SAT)`、`select_sound_mode(DIRECT)` 是否稳定接受；
4. Denon `volume_up/down` 的历史实测步进仅作为 B9.1 根因证据；Listening Volume relative 已改为 percentage `volume_set`，不再以 native step 作为策略；
5. HA service blocking 返回与 entity state_changed 的时序；
6. 新 listening-volume MCP tools 出现后，Qwen frontend 配置能按现有逐工具 `enabled` 机制屏蔽三个原始音量工具。

这些验证只决定 timeout 和少量实现参数，不重新讨论架构。

## 19. 设计结论

本分支采用一个简单且可验证的职责划分：

```text
显式点歌/切歌
 -> HA Denon Playback Guard
 -> 必要时 ON + CBL/SAT + DIRECT
 -> MPD-Server mutation

普通音量命令
 -> HA Listening Volume Router
 -> Denon on ? Denon : Tivoo

明确设备音量
 -> 严格指定目标，不做 auto 猜测
```

最重要的边界是：

- MPD-Server 继续唯一管理音乐业务；
- Denon 只管理真实功放输出；
- Tivoo 和 Denon 音量不互相同步；
- 本地识别与 Qwen/MCP 复用同一确定性音量路由；
- Qwen 不直接读取状态后编排 Denon；
- 正常播放动作只做一次 Denon state read，不引入周期检查；
- AutoPlay 自然换曲不触发功放检查；
- 异常时才允许额外状态读取；
- 业务失败必须有短语音 + Tivoo `error` 可见反馈；本地语音消费内部稳定错误事实，Qwen 语音消费 MCP 边界的安全错误文本，显示只依赖真实失败事件而不解析模型回复或 MCP 错误文本；
- 不修改、不依赖当前活动的 `feature/tivoo-autonomous-workflows` 分支。
