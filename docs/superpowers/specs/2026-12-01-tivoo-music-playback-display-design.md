# Tivoo 音乐播放常驻显示、全局功放音量提示与语音 Duck 设计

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

再增加一个独立的全局 `ReceiverVolumeDuck`：当 Tivoo **确认唤醒成功**并进入真实语音会话时，只要 Denon 当前已开机且 `volume_level` 有效，就记录当前功放主音量，并把功放音量临时限制到 **38%**。该行为与 MPD 是否播放、Denon 当前输入源、sound mode、音乐最初由哪个入口启动都无关。最终恢复仍以 S3 上报的真实 response playback 生命周期为主要边界，而不是 Qwen 文本生成完成、HA `TTS_END` 或其它上层“逻辑结束”事件。

本设计继续遵守现有原则：

- MPD-Server 是歌曲、Queue、Playback、AutoPlay、position 的唯一音乐业务权威；
- Denon HA 实体是功放电源、输入源、sound mode 和主音量的设备状态来源；
- Tivoo 只消费已有 HA 状态，不建立第二份音乐或功放业务权威；
- `ReceiverVolumeDuck` 只通过 Denon 标准 HA `volume_set` 临时降低/恢复功放主音量，不改变 MPD 播放、Queue、AutoPlay、Denon 电源、输入源或 sound mode；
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

### 2.6 语音期间全局功放音量 Duck 与恢复

该行为只看**全局 Denon 实体真实状态**，不依赖 MPD，也不区分当前是 DAC、电视、Apple TV 或其它输入源。

固定配置：

```text
RECEIVER_DUCK_VOLUME = 0.38
```

当唤醒真正被确认时，而不是仅检测到 VAD 人声或唤醒候选时，为本次有效语音会话建立一个轻量 `ReceiverVolumeDuck` ownership。

如果确认唤醒时：

```text
denon.state == "on"
AND volume_level 是 0.0..1.0 的有效数字
```

则：

1. 记录 `restore_volume = 当前 volume_level`；
2. 计算 `duck_volume = min(restore_volume, 0.38)`；
3. 仅当当前音量高于 38% 时调用一次标准 `media_player.volume_set(0.38)`；
4. 当前音量本来就 <=38% 时不做任何增音操作，但仍保留本次会话的 duck ownership，便于处理会话期间后续的全局音量变化。

因此“固定压低到 38%”的含义是**把 38% 作为语音期间的音量上限**，绝不能把原本 20%/30% 的功放反向提高到 38%。

如果唤醒确认时 Denon 是 `off`、unavailable/unknown、实体不存在或 `volume_level` 无效：

- 不调用 `turn_on`；
- 不猜音量；
- 不修改 source/sound mode；
- 当前时刻不做 duck。

`ReceiverVolumeDuck` 在整个有效语音会话期间继续监听同一个 Denon 实体。如果功放原本关闭但在会话期间变为 `on`，并首次得到有效 `volume_level`，则此时记录该音量为 `restore_volume`，再按同样规则把高于 38% 的音量压到 38%。这样由语音命令或其它入口在会话中途打开功放时，也不会让背景声音盖过 Tivoo 后续播报。

### 2.7 语音期间用户手动调节功放音量

Duck 期间仍以 Denon 的**全局真实音量变化**为准。系统必须区分自己刚刚发出的 `volume_set` 与后续外部变化。

若用户通过遥控器、Denon App、HA、其它自动化或其它入口主动改变音量：

- 该新值成为最新 `restore_volume`，代表用户最新意图；
- 若新值 >38%，系统再调用一次 `volume_set(0.38)`，语音期间继续维持 38% 上限；
- 若新值 <=38%，保持该值，不把它提高到 38%；
- 最终恢复时恢复到这个**最新用户目标值**，而不是最初唤醒时的旧值。

例如：

```text
原音量 50% -> 系统 duck 到 38%
用户手动调到 60% -> 记录 restore_volume=60% -> 再 duck 到 38%
最终语音结束 -> 恢复 60%
```

以及：

```text
原音量 50% -> 系统 duck 到 38%
用户手动调到 20% -> 记录 restore_volume=20% -> 保持 20%
最终语音结束 -> 仍为 20%
```

这种处理避免语音结束时恢复一个已经被用户明确否定的旧音量。

### 2.8 S3 真实播完与恢复边界

普通单轮回复中，恢复以 S3 针对当前 **response playback_id** 回报的真实物理播放状态为准：

- `playing`：证明真正开始从 S3 发声；
- `completed`：若没有进入 follow-up，允许恢复；
- `stopped / interrupted / failed`：不直接在该事件瞬间恢复，交给当前 turn/session 的最终清理，避免新 turn 接管时产生音量瞬间跳高。

本地 HA TTS、本地 action acknowledgement 和 Qwen 回复都必须落到同一套 response playback ownership；ready/follow-up prompt 由现有 `PromptSoundPlayer` 单独识别，不能误当作最终 response completion。

如果 response `completed` 后立即进入 follow-up 续聊窗口，继续保持 duck，不先恢复再重新压低。直到最终回复物理播放完成、follow-up timeout/cancel 或整个会话明确结束，才执行一次最终恢复。

若本轮没有产生 response playback、播放失败或流程在播音前结束，turn/session 的最终清理仍必须释放 duck；如果本次确实修改过 Denon 音量且 Denon 当前仍 `on`，恢复到最新 `restore_volume`。

### 2.9 Denon 掉线后的单次挂起恢复

如果 `ReceiverVolumeDuck` 已经成功把 Denon 音量压低，但在最终恢复前 Denon 变为 `unavailable/unknown` 或实体暂时无法读取，则**不能直接丢弃恢复意图**。

此时记录一个轻量、一次性的：

```text
pending_restore = true
restore_volume = 最新用户目标音量
duck_observed_volume = 系统最后一次成功 Duck 后 HA 实际回报的音量
```

这里使用 `duck_observed_volume`，而不是死写 `0.38`，因为 Denon/HA 可能按设备原生音量步进量化目标值。由于保存的是 **Duck 后 HA 已经实际回报的值**，设备步进量化已经被吸收到该基线中；后续重连比较不得再额外容忍“一个设备音量步进”的差异。

在 Tivoo integration 仍然加载的前提下，不做定时轮询、不循环重试；只监听 Denon 实体重新从 unavailable/unknown 变为可用。重连后：

1. Denon 仍为 `on`；
2. 当前 `volume_level` 有效；
3. 当前音量仍与系统最后记录的 `duck_observed_volume` 相同；实现只允许浮点表示/序列化造成的极小数值误差，容差必须显著小于一个真实 Denon 音量档位，绝不能把用户手动改变一个音量步进当成相同值；
4. `pending_restore == true`；

才调用**一次** `volume_set(restore_volume)`，成功或失败后都清除该次 pending ownership，不建立重试循环。

如果重连后发现：

- Denon 已经 `off`；
- 当前音量与 `duck_observed_volume` 明显不同；
- 用户/其它自动化已经产生新的有效音量意图；

则认为原来的恢复意图已经过期，直接取消 `pending_restore`，绝不能覆盖当前真实用户状态。

例如：

```text
55% -> Duck 到设备实际回报的 38%
-> Denon HA 暂时 unavailable
-> 会话结束，记录 pending_restore=55%
-> Denon 重连，当前仍 38%
-> 恢复一次到 55%
```

而：

```text
55% -> Duck 到 38%
-> Denon 掉线
-> 用户在设备侧把音量改为 25%
-> Denon 重连后 HA 回报 25%
-> 取消 pending_restore，不恢复 55%
```

该 pending 只用于回收本组件已经成功造成的临时降音，不是一般意义上的“功放命令重试队列”。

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

本设计使用 `state + source` 判断音乐输出链是否适合显示；`volume_level` 驱动全局音量提示。`ReceiverVolumeDuck` 只依赖 Denon `state + volume_level`，明确**不依赖 source 或 sound_mode**。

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

### 3.4 S3 真实语音播放状态

当前语音链已经以 `playback_id` 关联 S3 实际播放，并通过统一 `on_playback(playback_id, state)` 收到：

- `playing`；
- `completed`；
- `stopped`；
- `interrupted`；
- `failed`。

现有代码也已经区分：

- Qwen response playback；
- HA 本地 TTS playback；
- S3 本地 action acknowledgement；
- ready/follow-up prompt playback。

因此 `ReceiverVolumeDuck` 不需要新增“Qwen 完成”和“本地 TTS 完成”两套判断，更不应使用 `TTS_END` 替代物理播完。

### 3.5 连接状态来源

本设计不自行探测 MPD-Server 或 Denon 网络连通性，而是使用 HA 已有实体状态作为唯一连接可用性判断：

- MPD HA media_player `unavailable/unknown` -> 音乐显示 fail-closed，清除 `MUSIC_PLAYBACK`，不继续使用旧 position/state 猜测；
- MPD 恢复可用 -> 按最新 coordinator snapshot 重新建立播放/暂停显示，不补造离线期间的切歌提示；
- Denon `unavailable/unknown` -> 音乐显示 fail-closed，音量提示不使用旧值，`ReceiverVolumeDuck` 不发新 volume 命令；
- Denon 恢复可用 -> 普通音量 observer 只重新建立真实 baseline；若存在合法 `pending_restore`，由 2.9 的单次恢复规则单独处理。

MPD-Server 掉线不会阻塞 `ReceiverVolumeDuck`，因为 Duck 只依赖 Denon HA 实体。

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

### 4.1 语音期间背景声音处理方案

#### 方案 D：暂停/恢复 MPD

优点是 MPD 音乐可以完全静音。

缺点是只覆盖 MPD/DAC 场景，无法覆盖电视、Apple TV 或其它 Denon 输入；还需要处理播放 target、AutoPlay、切歌、resume 等额外状态。

**不采用。**

#### 方案 E：直接 mute/unmute Denon

逻辑简单，但会覆盖用户原有 mute 语义，而且完全静音会让交互突兀；恢复时还需要区分“原本就 mute”与“系统临时 mute”。

**不采用。**

#### 方案 F：Denon 全局主音量固定 Duck 到 38%

确认唤醒后，只要 Denon 开机且音量有效，就记录当前主音量，并把语音期间的功放主音量限制为最多 38%；最终依据匹配 response `playback_id` 的 S3 真实播放终态恢复。

优点：

- 与 MPD 是否播放无关；
- 与 Denon 输入源和 sound mode 无关；
- 电视、Apple TV、DAC 等所有 Denon 声音统一覆盖；
- 不修改歌曲、Queue、AutoPlay、position 或播放 target；
- 本地 TTS、本地 ACK、Qwen 共用同一真实播完边界；
- 只需要现有 HA Denon `volume_level` + `volume_set`。

**本设计采用方案 F，固定 Duck 上限为 38%。**

## 5. 建议结构

建议保持两个职责独立的组件，名称可在实施时调整：

- `MusicDisplayObserver`：只读全局 MPD/Denon 状态并维护显示 intent；
- `ReceiverVolumeDuck`：只负责有效语音会话期间 Denon 主音量的记录、38% 上限和最终恢复。

逻辑结构：

```text
MPD-Server realtime
        ↓
mpd_server coordinator
        ↓
HA media_player.mpd_server ──────> MusicDisplayObserver
                                          ↑
Denon HA media_player ────────────────────┤
        │                                 ↓
        │                        ExpressionCoordinator
        │                                 ↓
        │                           Tivoo display
        │
        └────> ReceiverVolumeDuck <──── confirmed wake + S3 AUDIO_STATE
                       │
                       └──── HA media_player.volume_set
```

`MusicDisplayObserver` 不得：

- 调用 MPD mutation；
- 调用 Denon power/source/mode service；
- 修改 Queue；
- 修改 AutoPlay；
- 直接写 raw SPP。

`ReceiverVolumeDuck` 允许的设备 mutation 仅限 Denon 标准 HA `media_player.volume_set`。它不得：

- pause/resume MPD；
- 直接调用 MPD-Server 私有接口；
- 操作 Queue/AutoPlay；
- turn_on/turn_off Denon；
- 切换 Denon source/sound mode；
- 使用 mute/unmute 代替 volume duck。

Duck 与恢复都必须基于 Denon HA 实体的真实 `volume_level`，不维护第二份功放业务状态。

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
2. 当前有效语音会话的核心生命周期显示高于所有本设计新增层；这里明确包括现有 `WAKE_CONFIRMED`、`SPEAKING`、`TOOLUSE`、`THINKING`、`ACTIVE_LISTENING`、`FOLLOWUP_WAIT`，不能因为当前 enum 声明位置不同而让新增音乐/音量层插入这些状态之间；`AI_MOOD` 保持现有相对优先级，本功能不借机把它抬高到 `EXPLICIT_CONTENT` 之上；
3. 全局 `RECEIVER_VOLUME` 提示高于非语音普通内容，确保即使当前没有播放音乐也能出现；
4. 用户明确要求的持久/显式 `EXPLICIT_CONTENT` 仍应高于自动切歌提示和音乐常驻层；
5. `TRACK_ANNOUNCEMENT` 高于 `MUSIC_PLAYBACK`；
6. `MUSIC_PLAYBACK` 高于 idle；
7. ScreenPowerGate 高于上述全部可见内容。

建议关系：

```text
ERROR
  ↓
active conversation lifecycle states
(WAKE_CONFIRMED / SPEAKING / TOOLUSE / THINKING /
 ACTIVE_LISTENING / FOLLOWUP_WAIT)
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

现有 voice 内部各状态之间的相对规则保持原合同；实施只需要保证上述核心会话生命周期状态高于新增层，不借本功能重排它们彼此之间的既有顺序。现有 `AI_MOOD` 与 `EXPLICIT_CONTENT` 的相对顺序也保持不变。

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
- 不猜测其它 media_player；
- 进入事件驱动的 **late binding** 状态，而不是把“启动时未找到”永久固化为本次 Tivoo 生命周期的结果。

Tivoo 与 `mpd_server` 当前没有 manifest 级加载顺序依赖，因此 HA 重启/集成 reload 时允许 Tivoo 先于 MPD 实体出现。observer 必须通过 HA 现有 entity registry / state 生命周期事件或等价事件驱动机制重新执行同一“唯一有效 `mpd_server` media_player”发现逻辑：

- 后续首次出现唯一合法 MPD entity -> 自动绑定，建立当前 identity baseline，并按最新 MPD + Denon snapshot 建立 playing/paused/none；不补发初始化切歌提示；
- 已绑定 MPD entity 被移除/注销，或候选集合变得不再唯一 -> 立即解绑并 fail-closed 清除 `MUSIC_PLAYBACK`，回到 late binding；
- late binding 不允许固定 timer、周期扫描 entity registry 或网络轮询。

### 10.2 SPP 重连

继续由 `ExpressionCoordinator` 的现有重放语义处理。

observer 不直接感知 raw SPP，也不自行重发协议帧。

### 10.3 Tivoo integration unload

必须：

- 如果 `ReceiverVolumeDuck` 当前仍拥有一次有效临时降音，并且 Denon 当前仍 `on` 且音量有效，先尝试**最多一次**恢复到最新 `restore_volume`；
- 如果 Denon 已 off 或音量不可信，不为了 unload 开机、重试或猜测音量；
- 如果只是 Denon 暂时 unavailable/unknown 且当前 integration 仍处于正常运行，不清除恢复意图，转为 2.9 定义的 `pending_restore`；真正执行 integration unload 时不新增持久化恢复队列；
- unsubscribe MPD listener；
- unsubscribe Denon listener；
- cancel progress timer；
- clear 本设计拥有的临时/常驻 intents；
- 清除 duck ownership，避免 reload 后继承旧会话。

这里的恢复只是回收 `ReceiverVolumeDuck` 自己造成的临时降音，不允许为了恢复去修改 Denon 电源、source 或 sound mode。

## 11. 高优先级覆盖时的行为

### 11.1 语音唤醒与 ReceiverVolumeDuck

Denon 开机时用户成功唤醒 Tivoo：

```text
confirmed wake
 -> read Denon HA state
 -> if on + valid volume: capture restore_volume
 -> if volume > 38%: volume_set(38%)
 -> WAKE / LISTENING / THINKING / TOOL
 -> response playback on S3
 -> S3 completed
 -> 若进入 follow-up，继续保持 duck
 -> 最终会话结束
 -> restore latest restore_volume once
 -> release duck ownership
```

该流程完全不读取 MPD 播放状态，也不要求 Denon 处于 `CBL/SAT` 或 `DIRECT`。只要功放开着，不论电视、Apple TV、DAC 或其它输入源，都统一适用。

当前音量 <=38% 时不调用 `volume_set(38%)`，避免所谓“压低”反而把音量升高。

### 11.2 音量变化发生在语音期间

全局 `RECEIVER_VOLUME` 显示继续监听所有真实 Denon 音量变化，包括 `ReceiverVolumeDuck` 自己造成的 38% 和最终恢复。

由于 active voice lifecycle 显示优先级更高：

- duck 到 38% 时的音量提示通常被语音动画覆盖；
- 最终恢复若发生在语音动画退出后，可以正常显示恢复后的音量 1.5 秒；
- 不需要为 duck 额外建立第二套音量显示逻辑。

### 11.3 切歌发生在语音期间

切歌、点歌、AutoPlay、pause/resume 等 MPD 行为与 `ReceiverVolumeDuck` 无直接耦合。音乐业务继续按现有 MPD-Server 合同运行；Duck 只控制 Denon 主音量。

更新当前 song 与 MUSIC_PLAYBACK 基础状态，但不在语音结束后补播陈旧的“正在播放”文字。

### 11.4 Follow-up 与中断

- 第一段 response playback `completed` 后如果立即进入 follow-up，继续保持 duck，不先恢复到原音量；
- follow-up prompt 的 completed 不是最终恢复条件；
- 新 turn 打断旧 response 时，`interrupted/stopped` 不应制造“恢复一下又立即 duck”的音量跳变，由 successor turn 继承同一 duck ownership；
- 最终 follow-up timeout/cancel、最终回复完成或 session 明确结束时，才执行一次恢复。

### 11.5 用户音量意图优先

Duck 生命周期内如果观察到**非本组件自己发出的** Denon 音量变化，则把该值当成用户/外部系统的最新意图：

- 更新 `restore_volume`；
- 新值 >38% 时，再压回 38%；
- 新值 <=38% 时保持该值；
- 最终恢复使用最新 `restore_volume`。

组件自己发出的 duck/restore 变化必须通过调用 context 或等价的 pending-write 标识识别，不能误判为用户的新意图，否则会把 `restore_volume` 错误覆盖成 38%。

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

`ReceiverVolumeDuck` 还必须 fail-safe：

- duck 前 Denon off/unavailable/unknown 或 volume 无效：不动作；
- `volume_set(0.38)` 失败：不得假装已经 duck，也不得循环重试；如果未成功改变音量，就不需要做虚假的恢复；
- response playback 没有产生：在 turn/session 最终清理时尝试释放 duck；
- `failed/stopped/interrupted` 且没有 successor turn：由最终清理执行一次恢复；
- 恢复时 Denon 已 `off`：不自动开机，直接取消本次恢复；
- 恢复时 Denon 暂时 `unavailable/unknown`：若 integration 仍正常运行，转为一次性 `pending_restore`，等待实体重新可用事件，不轮询、不定时重试；
- Denon 重连后当前音量已明显偏离 `duck_observed_volume`：视为用户/设备侧已有新意图，取消 pending，不覆盖；
- 恢复 `volume_set(restore_volume)` 失败：最多失败一次，不循环重试，不操作 source/power 作为补救。

## 13. 非目标

本设计不做：

- 修改 MPD-Server 后端；
- 直连 MPD 6600；
- 为显示增加 MPD/Denon 高频轮询；
- 因语音唤醒而 pause/resume MPD；
- 因 Duck 自动开机或关闭 Denon；
- 因 Duck 自动切换 Denon source/sound mode；
- 用 mute/unmute 代替 38% 主音量 Duck；
- 根据麦克风制作“真实频谱”；
- 专辑封面下载/缩放；
- 歌词逐句同步；
- mute 专用 UI；
- Zone2 显示；
- 把 MPD 硬件音量和 Denon 主音量绑定；
- 因纯显示状态不一致而修改真实播放状态。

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
- VAD/唤醒候选但未确认时不 Duck；
- confirmed wake + Denon on + volume 50% -> 只调用一次 volume_set(38%)；
- confirmed wake + Denon on + volume 25% -> 不把音量提高到 38%；
- confirmed wake + Denon on，无论 source/sound_mode 是什么都执行同样 Duck 规则；
- confirmed wake + Denon off/unavailable/volume 无效 -> 不开机、不猜音量、不 Duck；
- 唤醒时 Denon off，但语音会话期间变为 on 且音量 >38% -> 首次得到有效音量后记录并 Duck；
- 本地 HA TTS、本地 ACK、Qwen response 都以匹配的 S3 response playback_id 物理终态驱动恢复；
- `TTS_END` / Qwen response complete 不会提前恢复音量；
- ready/follow-up prompt completion 不会误恢复音量；
- follow-up 窗口期间保持 Duck，最终 follow-up 结束后才恢复；
- response 被新 turn 打断时不出现“恢复再 Duck”的音量跳变；
- Duck 期间用户从 38% 手动调到 60% -> 记录最新 restore=60%，重新 Duck 到 38%，最终恢复 60%；
- Duck 期间用户从 38% 手动调到 20% -> 保持 20%，最终不跳回旧的高音量；
- 组件自己的 volume_set(38%) 不会被误判成外部音量意图；
- Duck 期间 MPD 切歌/点歌/pause/resume 不触发任何 MPD 特殊处理；
- 最终恢复只调用 Denon volume_set，不碰 power/source/sound_mode；
- response playback 未产生或失败时，session 清理不会永久留下 38% 临时音量；
- Denon 在 Duck 后、恢复前变 unavailable -> 建立一次性 pending，不循环重试；
- Denon 重连且音量仍保持系统实际 Duck 回报值（仅容忍浮点表示误差，不容忍一个真实音量步进）-> 只恢复一次到最新 restore_volume；
- Denon 重连后音量已经变化，包括仅改变了一个真实 Denon 音量步进 -> 取消 pending，不覆盖用户/设备侧新值；
- Tivoo 启动时 MPD entity 尚未出现 -> 音乐显示先关闭；后续实体出现后通过 HA 事件驱动 late binding 自动接入且不补发旧切歌提示；
- 已绑定 MPD entity 被移除/变得不唯一 -> 清除音乐显示并回到事件驱动 late binding，无周期扫描；
- MPD-Server unavailable -> 清除音乐显示，恢复后按最新 snapshot 重建，不影响 ReceiverVolumeDuck；
- integration unload/reload 发生在有效 Duck 期间时，最多尝试一次当前可执行的恢复，不为 reload 新增持久化恢复队列；
- 语音结束后恢复音乐显示的最新播放进度；
- ScreenPowerGate off 时不被音乐/音量偷偷点亮；
- integration reload 不产生虚假的切歌提示；
- 无新增固定网络轮询。
