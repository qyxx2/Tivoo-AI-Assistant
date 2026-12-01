# Tivoo 音乐播放常驻显示、全局功放音量提示与语音占用设计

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

再增加一个独立的全局 `VoiceMusicHold`：当 Tivoo **确认唤醒成功**并进入真实语音会话时，如果当前全局 MPD 状态与 Denon 输出链表明用户正在通过 `CBL/SAT` 听音乐，则立即暂停 MPD。该暂停与音乐最初由哪个入口启动无关；语音期间任何入口重新让这条真实音乐链进入 `playing`，都应再次压回 `paused`。最终恢复以 S3 上报的真实 response playback 生命周期为主要边界，而不是 Qwen 文本生成完成、HA `TTS_END` 或其它上层“逻辑结束”事件。

本设计继续遵守现有原则：

- MPD-Server 是歌曲、Queue、Playback、AutoPlay、position 的唯一音乐业务权威；
- Denon HA 实体是功放电源、输入源、sound mode 和主音量的设备状态来源；
- Tivoo 只消费已有 HA 状态，不建立第二份音乐或功放业务权威；
- `VoiceMusicHold` 只通过标准 HA `media_player` 服务临时暂停/恢复当前全局 MPD 播放，不保存第二份 Queue/曲目权威；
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

### 2.6 语音期间全局音乐暂停与恢复

该行为使用**全局真实播放状态**，不区分音乐是否由 Tivoo 语音发起。

定义：

```text
receiver_music_path_active =
    denon.state == "on"
    AND denon.source == "CBL/SAT"

audible_music_playing =
    mpd.state == "playing"
    AND receiver_music_path_active
```

当唤醒真正被确认时，而不是仅检测到 VAD 人声或唤醒候选时，就为本次有效语音会话建立一个轻量 `VoiceMusicHold` ownership。它始终监听全局 MPD/Denon 状态，但只有真正遇到可听音乐时才产生 pause/resume 资格：

- 若确认唤醒当下 `audible_music_playing == true`，立即通过标准 HA `media_player.media_pause` 暂停 MPD，并把 `resume_eligible` 设为 true；
- 若 MPD 原本已经 paused，或 Denon 没有处于 `on + CBL/SAT`，hold 仍然存在，但初始 `resume_eligible == false`，不会凭空承诺稍后恢复；
- pause 必须发生在 ready prompt / command listening 之前，避免音乐与 Tivoo 的提示音、聆听和后续语音重叠。

`VoiceMusicHold` 生命周期内继续监听**同一个全局 MPD media_player 与 Denon 实体**。如果任何入口使 `audible_music_playing` 再次成立，例如：

- HA/手机/MPD 客户端手动恢复；
- 本地命令“继续播放”；
- 下一首/上一首；
- Qwen 点歌或切歌；
- AutoPlay 或其它现有入口令 MPD 再次进入 playing；
- 语音期间 Denon 从其它 source 切回 `CBL/SAT`，而 MPD 此时已经 playing；

则 hold 执行一次 pause，使音乐在整个有效语音占用期间保持静音，并把 `resume_eligible` 设为 true。也就是说，即使唤醒当下没有播放，语音进行到一半才由手机、HA、MPD 客户端或语音工具启动音乐，也会被同一全局 guard 捕获并在最终会话结束后恢复。它不依赖命令来源，也不维护“由语音启动的播放”名单。

语音回复的恢复边界以 S3 针对当前 **response playback_id** 回报的真实播放状态为准：

- `playing`：证明真正开始从 S3 发声；
- `completed`：正常情况下允许进入恢复判定；
- `stopped / interrupted / failed`：不直接依据这个事件贸然恢复，交给当前 turn/session 的清理或 successor turn 接管，避免中断时短暂恢复音乐又马上暂停。

本地 HA TTS、本地 action acknowledgement 和 Qwen 回复都必须落到同一套 response playback ownership；ready/follow-up prompt 由现有 `PromptSoundPlayer` 单独识别，不作为释放 hold 的 response completion。

恢复前必须重新读取当前全局状态，而不是使用唤醒时的旧快照。仅当：

```text
hold.resume_eligible == true
AND mpd.state == "paused"
AND denon.state == "on"
AND denon.source == "CBL/SAT"
AND 当前语音占用已经真正结束
```

才调用一次标准 `media_player.media_play`。

因此：

- 语音期间用户手动关掉 Denon，不会在回复结束后被自动重新打开；
- 用户把 Denon 切到其它输入源，不会被自动抢回 `CBL/SAT`；
- MPD 当前 target/歌曲在语音期间已经变化时，不恢复旧曲快照，而由现有 MPD-Server `media_play` 恢复**当下最新权威 target**；
- MPD 已经不再是 paused、实体 unavailable 或 target 已不可恢复时，不猜测、不重试、不制造第二套恢复状态。

明确的“暂停音乐”或“停止播放音乐”属于用户改变最终意图：必须取消本次 hold 的 `resume_eligible`。其中 stop 继续遵守现有合同：pause MPD 后关闭 Denon；语音结束后绝不能因 hold 再次开机。若同一语音占用后续又出现新的真实 `audible_music_playing`（例如用户随后又明确点歌/继续播放），则以这个更新后的全局事实重新获得 resume eligibility；最终行为以最新真实状态和最新用户意图为准。

如果正常回复结束后进入 follow-up 续聊窗口，hold **跨 follow-up 保持**，不在第一段 TTS 播完后立刻恢复音乐。直到最终回复完成、follow-up timeout/cancel 或整个会话明确结束，才执行最终恢复判定。这避免恢复的音乐直接干扰用户回答下一句。

若本轮在产生 response playback 前失败或根本没有需要播放的回复，session/turn 的最终清理必须释放 hold；符合上述恢复条件时恢复，否则静默释放，保证异常不会永久把音乐卡在暂停。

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

因此 `VoiceMusicHold` 不需要新增“Qwen 完成”和“本地 TTS 完成”两套判断，更不应使用 `TTS_END` 替代物理播完。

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

### 4.1 语音期间音乐互斥方案

#### 方案 D：按 Qwen/HA TTS 的逻辑结束恢复

实现简单，但文本/合成结束可能早于 S3 真正播完，本地 ACK 与 Qwen 还会形成不同路径。

**不采用。**

#### 方案 E：唤醒后固定延时再恢复

无法适配回复长度、工具调用、follow-up 和播放中断。

**不采用。**

#### 方案 F：全局 MPD/Denon 状态守护 + S3 response playback 物理终态

唤醒确认后基于全局 `audible_music_playing` acquire hold；hold 生命周期内持续观察全局播放链；最终用匹配 response `playback_id` 的真实 S3 状态和会话终态决定 release。

优点：

- 不关心音乐最初从哪里启动；
- 本地 TTS、本地 ACK、Qwen 共用一套真实播完边界；
- 切歌/点歌发生在语音期间也不会提前出声；
- 可以自然跨 follow-up；
- 不需要 MPD-Server 新接口。

**本设计采用方案 F。**

## 5. 建议结构

建议保持两个职责独立的组件，名称可在实施时调整：

- `MusicDisplayObserver`：只读全局 MPD/Denon 状态并维护显示 intent；
- `VoiceMusicHold`：只负责语音占用期间基于全局状态临时 pause/resume MPD。

逻辑结构：

```text
MPD-Server realtime
        ↓
mpd_server coordinator
        ↓
HA media_player.mpd_server ───────────────┐
                                          │
Denon HA media_player ────────────────────┤
                                          ├──> MusicDisplayObserver
                                          │          ↓
                                          │   ExpressionCoordinator
                                          │          ↓
                                          │      Tivoo display
                                          │
confirmed wake + S3 AUDIO_STATE ──────────┴──> VoiceMusicHold
                                                     ↓
                                      HA media_player pause/play
```

`MusicDisplayObserver` 不得：

- 调用 MPD mutation；
- 调用 Denon power/source/mode service；
- 修改 Queue；
- 修改 AutoPlay；
- 直接写 raw SPP。

`VoiceMusicHold` 允许调用的播放 mutation 仅限标准 HA `media_pause` / `media_play`，且只用于本设计定义的临时语音占用。它不得：

- 直接调用 MPD-Server 私有接口；
- 直接操作 Queue/AutoPlay；
- 直接调用 Denon power/source/sound-mode service；
- 保存曲目副本并强制恢复旧歌曲。

恢复前要求 Denon 已经是 `on + CBL/SAT`，所以 `VoiceMusicHold` 不会为了恢复而主动开机或抢输入源。随后调用标准 `media_play` 时，仍允许既有 MPD HA integration 的 Playback Guard 按当前分支合同校正 `DIRECT`；这不是 hold 自己新增第二套 Denon 控制逻辑。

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

- 如果 `VoiceMusicHold` 当前有效且 `resume_eligible == true`，先按与正常 release 相同的全局条件执行**最多一次**安全恢复判定；只有 MPD 仍 paused 且 Denon 仍 `on + CBL/SAT` 时才允许 `media_play`；
- 如果条件不满足，不为了 unload 操作 Denon 或猜测 MPD 状态；
- unsubscribe MPD listener；
- unsubscribe Denon listener；
- cancel progress timer；
- clear 本设计拥有的临时/常驻 intents；
- 清除 hold ownership，避免 reload 后继承旧会话状态。

这里的恢复不是普通 unload 主动改变音乐，而是回收 `VoiceMusicHold` 自己已经造成的临时 pause，避免 integration reload 把音乐永久遗留在暂停状态。

## 11. 高优先级覆盖时的行为

### 11.1 语音唤醒与全局音乐占用

音乐正在真实输出时用户成功唤醒 Tivoo：

```text
MPD playing + Denon on/CBL-SAT
 -> confirmed wake
 -> VoiceMusicHold acquire
 -> media_pause
 -> WAKE / LISTENING / THINKING / TOOL
 -> response playback on S3
 -> S3 completed
 -> 若进入 follow-up，继续保持 hold
 -> 最终会话结束
 -> 重新读取 MPD + Denon 全局状态
 -> 条件仍允许时 media_play
 -> release hold
 -> display recompute
```

这里的 MPD playing 不区分来源。手机、HA、MPD 客户端、AutoPlay、Tivoo 本地命令、Qwen tool 等只要最终改变同一个权威 MPD entity，hold 都观察到同一状态。

语音期间若任何入口令 `MPD playing + Denon on/CBL-SAT` 再次成立，hold 立即再次 pause。这样“播放夜曲”“下一首”“继续播放”等命令可以完成真实业务 mutation，但音乐不会抢在 Tivoo 的语音答复结束前出声。

恢复时应使用当前最新 MPD target 与 position 语义，而不是语音开始前的旧歌曲快照。

### 11.2 音量变化发生在语音期间

- 更新 `RECEIVER_VOLUME` intent；
- 1.5 秒 TTL 从真实变化时刻计算；
- voice 继续可见；
- 如果 voice 在 TTL 内结束，可显示剩余时间的最新音量；
- 如果 TTL 已过，不补播。

### 11.3 切歌发生在语音期间

更新当前 song 与 MUSIC_PLAYBACK 基础状态，但不在语音结束后补播陈旧的“正在播放”文字。

### 11.4 Follow-up 与中断

- 第一段 response playback `completed` 后如果进入 follow-up，继续持有 hold；
- follow-up prompt 的 completed 不是 release 条件；
- 新 turn 打断旧 response 时，`interrupted/stopped` 不应制造“恢复一下又立即暂停”的缝隙，而由 successor turn 继承同一语音占用；
- 最终 follow-up timeout/cancel、最终回复完成或 session 明确结束时，才进行一次恢复判定。

### 11.5 用户最终意图优先

语音期间如果用户明确执行：

- 暂停音乐；
- 停止播放音乐；

则取消 `resume_eligible`，本轮语音结束不自动恢复。

如果用户执行：

- 下一首/上一首；
- 点播另一首；
- 随机播放；
- 继续播放；

业务 mutation 仍按既有 MPD-Server 合同执行；只要语音占用仍有效且真实输出链再次变成 playing，hold 重新 pause，最后恢复**新的当前权威 target**。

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

`VoiceMusicHold` 还必须 fail-safe：

- pause 失败：不假装已经静音，记录/走现有错误路径，不建立错误的恢复承诺；
- response playback 没有产生：在 turn/session 清理时释放 hold；
- `failed/stopped/interrupted` 且没有 successor turn：由最终清理执行一次恢复判定；
- 恢复前 MPD/Denon 状态不可信：不调用 `media_play`，直接释放 hold；
- 恢复 service 失败：不得循环重试、不得操作 Denon 补救，交给现有错误观测/反馈。

## 13. 非目标

本设计不做：

- 修改 MPD-Server 后端；
- 直连 MPD 6600；
- 为显示增加 MPD/Denon 高频轮询；
- 自动把 Denon 抢回 CBL/SAT；
- 自动把 sound mode 抢回 DIRECT；
- `VoiceMusicHold` 为恢复音乐而自行实现第二套 Denon power/source/sound-mode 控制；恢复仍只走既有标准 `media_play` 合同；
- 根据麦克风制作“真实频谱”；
- 专辑封面下载/缩放；
- 歌词逐句同步；
- mute 专用 UI；
- Zone2 显示；
- 把 MPD 硬件音量和 Denon 主音量绑定；
- 因**纯显示状态**不一致而修改真实播放状态；真实播放的临时 pause/resume 只允许由 `VoiceMusicHold` 在有效语音占用期间执行。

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
- 非语音入口启动的全局 MPD 播放，在 confirmed wake 后同样被 pause；
- VAD/唤醒候选但未确认时不 pause；
- confirmed wake 时 MPD playing + Denon on/CBL-SAT 会在 ready prompt 前 pause；
- 语音期间手机/HA/MPD 客户端重新 play 会再次被 hold pause；
- 语音期间“下一首/上一首/点歌/继续播放”执行真实 mutation 后保持 paused，最终恢复新的当前 target；
- 明确“暂停音乐/停止播放音乐”取消 resume eligibility；
- 本地 HA TTS、本地 ACK、Qwen response 都以匹配的 S3 response playback_id 物理终态驱动；
- `TTS_END` / Qwen response complete 不会提前恢复音乐；
- ready/follow-up prompt completion 不会误释放 hold；
- follow-up 窗口期间持续暂停，最终 follow-up 结束后才恢复；
- response 被新 turn 打断时不出现短暂恢复音乐的缝隙；
- 语音期间 Denon 被关机或切离 CBL/SAT，结束时不调用 `media_play`，因此不自动开机/抢回输入源；
- 唤醒时没有播放、但语音期间其它入口启动全局可听音乐时，同样会被 pause，并在最终条件允许时恢复；
- response playback 未产生或失败时，session 清理不会永久留下 hold；
- 语音结束后恢复最新播放进度；
- ScreenPowerGate off 时不被音乐/音量偷偷点亮；
- integration reload 不产生虚假的音量提示或切歌提示；
- integration unload/reload 发生在有效 hold 期间时，不会把由 hold 造成的 MPD 暂停永久遗留；
- 无新增固定网络轮询。
