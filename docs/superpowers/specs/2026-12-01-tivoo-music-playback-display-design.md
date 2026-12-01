# Tivoo 音乐播放常驻显示与全局功放音量提示设计

> 日期：2026-12-01
> 分支：`feature/denon-avr-integration`
> 状态：设计稿，仅定义行为与边界，不包含实现计划或生产代码修改
> 关联设计：
> - `2026-11-29-mpd-server-ha-integration-design.md`
> - `2026-11-30-denon-avr-mpd-output-integration-design.md`
> - `2026-11-14-tivoo-expression-state-machine-design.md`

## 1. 目的

为 Tivoo 16×16 屏幕增加一个独立于语音会话的音乐显示层。

该显示层不能依赖“是否由 Tivoo 语音发起播放”。无论歌曲由语音、HA、手机端、MPD 客户端或其它现有入口触发，只要 MPD-Server 的权威播放状态与 Denon 实际输出链状态共同满足条件，Tivoo 就应自动进入对应的播放或暂停画面。

同时增加全局 Denon 音量提示：只要 HA 检测到 Denon 实体的真实 `volume_level` 发生变化，就临时显示 1.5 秒“音响图标 + 数字”，不要求 MPD 正在播放，也不要求 Denon 当前输入源是 DAC。

本设计继续遵守现有原则：

- MPD-Server 是歌曲、Queue、Playback、AutoPlay、position 的唯一音乐业务权威；
- Denon HA 实体是功放电源、输入源、sound mode 和主音量的设备状态来源；
- Tivoo 只消费已有 HA 状态，不建立第二份音乐或功放业务权威；
- 语音唤醒及后续 listening / thinking / tool / speaking 等现有会话动画优先于音乐显示；
- ScreenPowerGate 继续高于所有普通显示内容。

## 2. 用户可见行为

### 2.1 正常播放

仅当以下两个条件同时成立：

1. MPD HA `media_player` 的权威状态为 `playing`；
2. Denon 实体满足：
   - `state == on`
   - `source == CBL/SAT`

Tivoo 才显示常驻播放画面：

- 主体：16×16 像素风格旋转唱片；
- 底部：16 格播放进度条；
- 唱片动画由 Tivoo 已下发的多帧动画本地循环，不做逐帧网络推送。

`DIRECT` 不作为“是否显示音乐播放状态”的门槛。它是现有 Playback Guard 对听音模式的准备目标，但即使用户手工改变 sound mode，只要功放仍开机且实际输入源仍为 `CBL/SAT`，DAC 音频链路仍然成立，音乐显示不应因此消失。

### 2.2 暂停

仅当：

- MPD 状态为 `paused`；
- Denon `state == on`；
- Denon `source == CBL/SAT`；

Tivoo 才显示常驻暂停画面：

- 大号 `Ⅱ` 暂停图标；
- 底部保留暂停位置对应的进度条；
- 暂停期间进度不自行前进。

这是为了避免 MPD-Server 日常长期处于 `paused` 时，Tivoo 无条件常驻暂停图标。

如果 MPD 为 `paused`，但 Denon 已关机、输入源不是 `CBL/SAT`、状态 unavailable/unknown，则不显示音乐暂停层，恢复其它有效显示或 idle。

### 2.3 MPD playing 但输出链未成立

以下任一情况出现时，即使 MPD 为 `playing`，也不显示“正在播放”常驻画面：

- Denon 关闭；
- Denon unavailable / unknown / entity 不存在；
- Denon 当前 source 不是 `CBL/SAT`。

显示层不把“MPD 正在走播放进度”等价为“用户正在通过当前功放链路听音乐”。

这里不主动报错、不自动抢回输入源、不调用 Playback Guard。显示观察者只反映状态，不控制设备。

### 2.4 切歌提示

当当前歌曲 identity 发生变化，并且变化发生时音乐输出链满足：

- Denon `on + CBL/SAT`；
- MPD 已处于 `playing` 或随后进入 `playing`；

Tivoo 临时显示一次滚动文字：

`正在播放：<曲名>`

要求：

- 不显示“上一首”“下一首”箭头；
- 不额外显示歌手或专辑；
- 暂停后恢复同一首歌不重复显示；
- HA/Tivoo 重载时已有当前曲目不补发“正在播放”；
- 仅仅 Denon 从其它输入切回 `CBL/SAT`，而 MPD 当前曲目没有变化时，不伪造成一次切歌；
- 如果切歌提示当时被更高优先级语音动画完全覆盖，不在语音结束后补播已经过时的切歌文字。

V1 不为极小概率的“连续两首歌拥有完全相同 title/artist/album/duration 元数据”新增复杂 identity 协议。显示层可以使用当前 media_player 可见元数据组成轻量 dedupe key；它只用于决定是否重复显示提示，不参与任何播放控制权威。

### 2.5 功放音量全局提示

Denon 实体的有效 `volume_level` 发生实际变化时，Tivoo 显示 1.5 秒：

- 一个固定的像素音响/扬声器图标；
- 当前音量整数百分比，例如 `45`、`50`、`100`。

该提示是全局的，不依赖：

- MPD 是否 playing / paused / stopped；
- Denon 当前是否为 `CBL/SAT`；
- 音量变化是由 Tivoo 语音、HA、实体卡片、Denon 遥控器、Denon App 或其它入口产生。

但仍遵守现有两条更高层规则：

1. 语音会话动画优先于音量提示；
2. ScreenPowerGate 若明确要求息屏，音量变化不擅自点亮屏幕。

音量提示的具体规则：

- observer 启动时只建立当前 volume baseline，不因初始化显示一次；
- unavailable/unknown -> available 只建立新 baseline，不视为音量调整；
- 有效数字 -> 有效数字且值不同才触发；
- 单纯 state/source/sound_mode 变化不触发；
- mute 状态变化不在本设计范围；
- 1.5 秒内连续调节时，只更新为最新数字并重新开始 1.5 秒 TTL，不排队播放旧数值；
- 若音量提示被语音动画覆盖，TTL 仍按真实时间流逝，不在很久以后补播陈旧数值。

## 3. 当前真实能力与约束

### 3.1 MPD-Server HA 状态

现有 `mpd_server` integration 已通过：

- `GET /api/state`
- `WS /api/realtime`

维护权威 snapshot，并投影为标准 HA `media_player`。

当前实体已提供：

- state: playing / paused / idle；
- media_title；
- media_artist；
- media_album_name；
- media_duration；
- media_position；
- media_position_updated_at。

因此本功能不需要向 MPD-Server 增加新的轮询接口，也不需要 Tivoo 直接连接 MPD-Server HTTP/WebSocket。

### 3.2 Denon HA 状态

现有 Denon 实体：

`media_player.ke_ting_denon_avr_x1200w`

已确认可读：

- state；
- volume_level；
- source；
- sound_mode；
- mute；
- availability。

现有音乐输入常量：

`DENON_MUSIC_SOURCE = CBL/SAT`

现有听音模式目标：

`DENON_MUSIC_SOUND_MODE = DIRECT`

本设计只使用 `state + source` 判断音乐输出链是否适合显示；`volume_level` 单独驱动全局音量提示。

### 3.3 Tivoo 显示能力

当前项目已有：

- `ExpressionCoordinator`；
- owner/intent 式显示仲裁；
- ScreenPowerGate；
- 16×16 多帧 animation；
- CJK scrolling text renderer；
- 显式内容 TTL；
- SPP 重连后的 desired display 重放。

因此新功能应接入同一 Coordinator，不直接从 observer 向 SPP transport 写帧。

## 4. 方案比较

### 方案 A：定时轮询 MPD-Server + Denon

例如每 1 秒读取播放状态、position 和功放状态。

优点：实现思路直观。

缺点：

- 重复已有 MPD realtime；
- 产生无意义网络/HA 负载；
- 功放音量变化仍可能有一秒延迟；
- 会形成第二套状态刷新机制。

**不采用。**

### 方案 B：只在 Tivoo/HA 发出播放和音量命令时更新屏幕

优点：代码最少。

缺点：

- 手机、Denon 遥控器、其它 MPD 客户端和 HA UI 的变化都无法可靠反映；
- 与“显示必须反映真实状态而不是命令来源”直接冲突。

**不采用。**

### 方案 C：监听标准 HA 实体状态变化 + 本地显示计时器

- MPD 变化：监听现有 `mpd_server` media_player 的 HA state update；
- Denon 变化：监听 Denon media_player state update；
- 播放进度：仅在真正处于“MPD playing + Denon on + CBL/SAT”时，根据最近一次权威 `media_position / media_position_updated_at / media_duration` 安排下一格进度更新；
- 不通过计时器读取网络或 HA 服务。

优点：

- 手动播放和手动调音量都覆盖；
- 保持 MPD-Server 与 Denon 的既有权威边界；
- 无固定轮询；
- 与现有 Coordinator 和 HA 生命周期自然兼容。

**本设计采用方案 C。**

## 5. 建议结构

新增一个职责单一的 Tivoo 音乐显示观察者，名称可在实施时确定，例如：

`MusicDisplayObserver`

逻辑结构：

```text
MPD-Server realtime
        ↓
mpd_server coordinator
        ↓
HA media_player.mpd_server ───────┐
                                  │
Denon HA media_player ────────────┤
                                  ↓
                        MusicDisplayObserver
                                  ↓
                    ExpressionCoordinator intents
                                  ↓
                       existing Tivoo SPP transport
```

观察者不得：

- 调用 MPD mutation；
- 调用 Denon power/source/mode service；
- 修改 Queue；
- 修改 AutoPlay；
- 直接写 raw SPP。

它只计算当前应该存在的显示 intent。

## 6. 联合状态判定

定义纯显示层条件：

```text
receiver_music_path_active =
    denon.state == "on"
    AND denon.source == "CBL/SAT"
```

然后：

```text
MPD playing + receiver_music_path_active
    -> MUSIC_PLAYBACK(playing)

MPD paused + receiver_music_path_active
    -> MUSIC_PLAYBACK(paused)

MPD idle/stopped/unavailable
    -> clear MUSIC_PLAYBACK

Denon off/wrong source/unavailable
    -> clear MUSIC_PLAYBACK
```

该逻辑必须同时对 MPD 和 Denon 的状态变化响应。

例如：

- MPD 已 paused，Denon 从 off 开机并切到 CBL/SAT -> 出现暂停画面；
- MPD 已 playing，Denon 从其它 source 切到 CBL/SAT -> 出现唱片播放画面；
- MPD 仍 playing，Denon 切去 TV Audio -> 音乐常驻层立即撤销；
- MPD 已 paused，Denon 关机 -> 暂停画面立即撤销。

## 7. 播放进度设计

16×16 只需要 16 个可见进度档位。

进度格：

```text
segment = floor(position / duration * 16)
```

限制到 `0..16`。

### 7.1 playing

只在以下条件完整成立时安排下一次本地 timer：

- MPD playing；
- receiver_music_path_active；
- duration > 0；
- position 与 position_updated_at 有效。

timer 只计算“什么时候跨入下一格”，到时重新生成/选择对应进度帧。

它不向 MPD-Server发请求，不读取 Denon，不每秒刷新。

新的 MPD snapshot 到达时，以新的权威 position 重新校准并替换旧 timer。

### 7.2 paused

使用最近一次权威 position 计算固定进度格，不继续插值。

### 7.3 数据缺失

duration/position 无效时：

- 仍可显示唱片或暂停图标；
- 不伪造 0% 进度；
- 进度区域保持空白或无填充状态。

## 8. 显示优先级

新增的音乐相关内容必须进入现有 `ExpressionCoordinator`，而不是建立平行状态机。

要求：

1. `ERROR` 继续最高；
2. 当前有效语音会话的 wake/listening/thinking/tool/speaking/follow-up 等生命周期显示高于所有本设计新增层；
3. 全局 `RECEIVER_VOLUME` 提示高于非语音普通内容，确保即使当前没有播放音乐也能出现；
4. 用户明确要求的持久/显式显示仍应高于自动切歌提示和音乐常驻层；
5. `TRACK_ANNOUNCEMENT` 高于 `MUSIC_PLAYBACK`；
6. `MUSIC_PLAYBACK` 高于 idle；
7. ScreenPowerGate 高于上述全部可见内容。

建议关系：

```text
ERROR
  ↓
active voice lifecycle
  ↓
RECEIVER_VOLUME (1.5s)
  ↓
EXPLICIT_CONTENT
  ↓
TRACK_ANNOUNCEMENT
  ↓
MUSIC_PLAYBACK
  ↓
IDLE
```

现有 voice 内部各状态之间的相对规则尽量保持原合同，不因为增加音乐层而重写整套语音状态机。

## 9. 16×16 画面

### 9.1 Playing

- 上方约 14~15 行：旋转黑胶/唱片；
- 中心标签保持明显；
- 通过 3~4 帧高光/标签位移形成旋转感；
- 最底一行：16 格进度条。

不要实现假实时频谱。

### 9.2 Paused

- 中心大号 `Ⅱ`；
- 底部同一进度条；
- 静态画面，不做“仍在播放”的旋转动画。

### 9.3 Track announcement

复用现有 CJK scrolling text renderer，文本固定为：

`正在播放：<media_title>`

V1 播放一次完整滚动，不创建文字队列，不重复循环。

### 9.4 Receiver volume

静态 16×16 frame：

- 左侧或左上区域：像素音响/扬声器图标；
- 右侧/下方：0~100 整数；
- 不使用滚动文本；
- 数字应保证 100 仍可一次性完整显示。

## 10. 启动、重载和恢复

### 10.1 Observer 启动

启动时：

- 查找唯一有效的 `mpd_server` media_player；复用现有 local music 路径的 platform/registry 发现原则，不硬编码最终 entity_id；
- 读取 Denon 当前状态；
- 建立 Denon volume baseline；
- 根据 MPD + Denon 联合状态立即建立 playing/paused/none 的常驻 intent；
- 不显示一次初始化音量提示；
- 不显示一次“正在播放：xxx”。

如果找不到唯一 MPD entity：

- 音乐常驻显示保持关闭；
- Denon 全局音量提示仍可独立工作；
- 不猜测其它 media_player。

### 10.2 SPP 重连

继续由 `ExpressionCoordinator` 的现有重放语义处理。

observer 不直接感知 raw SPP，也不自行重发协议帧。

### 10.3 Tivoo integration unload

必须：

- unsubscribe MPD listener；
- unsubscribe Denon listener；
- cancel progress timer；
- clear 本设计拥有的临时/常驻 intents；
- 不改变 MPD 或 Denon 真实状态。

## 11. 高优先级覆盖时的行为

### 11.1 语音唤醒

音乐正在播放时用户唤醒 Tivoo：

```text
MUSIC_PLAYBACK
 -> WAKE
 -> LISTENING
 -> THINKING / TOOL
 -> SPEAKING
 -> voice generation end
 -> recompute
 -> 若 MPD + Denon 联合条件仍成立，恢复最新 MUSIC_PLAYBACK
```

恢复时应使用当前最新进度，而不是语音开始前的旧进度。

### 11.2 音量变化发生在语音期间

- 更新 `RECEIVER_VOLUME` intent；
- 1.5 秒 TTL 从真实变化时刻计算；
- voice 继续可见；
- 如果 voice 在 TTL 内结束，可显示剩余时间的最新音量；
- 如果 TTL 已过，不补播。

### 11.3 切歌发生在语音期间

更新当前 song 与 MUSIC_PLAYBACK 基础状态，但不在语音结束后补播陈旧的“正在播放”文字。

## 12. 错误与 fail-closed

以下情况音乐常驻层清除而不是猜测：

- MPD entity unavailable；
- MPD state 无法识别；
- Denon entity missing；
- Denon unavailable/unknown；
- Denon source 缺失；
- source != CBL/SAT。

显示观察本身不把这些状态升级为新的语音错误，因为它不是一次用户控制请求。

已有控制请求失败时的 Tivoo ERROR / 语音反馈继续使用 Denon 集成现有设计。

## 13. 非目标

本设计不做：

- 修改 MPD-Server 后端；
- 直连 MPD 6600；
- 为显示增加 MPD/Denon 高频轮询；
- 自动把 Denon 抢回 CBL/SAT；
- 自动把 sound mode 抢回 DIRECT；
- 根据麦克风制作“真实频谱”；
- 专辑封面下载/缩放；
- 歌词逐句同步；
- mute 专用 UI；
- Zone2 显示；
- 把 MPD 硬件音量和 Denon 主音量绑定；
- 因显示状态不一致而修改真实播放状态。

## 14. 后续实施时的最小验证面

后续计划至少覆盖：

- 手动 MPD 播放，而非语音发起；
- MPD paused + Denon off 不显示暂停；
- MPD paused + Denon on/CBL-SAT 显示暂停；
- MPD playing + Denon wrong source 不显示播放；
- Denon source 切入/切出 CBL/SAT 时常驻层正确建立/撤销；
- AutoPlay/手动/语音切歌均只显示一次“正在播放：曲名”；
- pause -> resume 同曲不重复切歌文字；
- Denon 遥控器手动调音量也显示 1.5 秒；
- 非播放状态调 Denon 音量也显示 1.5 秒；
- 连续调音量只保留最新数字并刷新 TTL；
- 语音动画覆盖音乐和音量；
- 语音结束后恢复最新播放进度；
- ScreenPowerGate off 时不被音乐/音量偷偷点亮；
- integration reload 不产生虚假的音量提示或切歌提示；
- 无新增固定网络轮询。
