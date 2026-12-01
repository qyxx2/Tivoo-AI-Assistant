# Tivoo 音乐播放常驻显示、全局功放音量提示与语音 Duck 合同矩阵

> 日期：2026-12-01
> 分支：`feature/denon-avr-integration`
> 权威设计：`docs/superpowers/specs/2026-12-01-tivoo-music-playback-display-design.md`
> 状态：合同矩阵；用于后续计划、实现、测试和验收，不包含实施步骤
> 关联合同：`2026-12-01-denon-avr-mpd-output-integration-contract-matrix.md`

## 1. 范围与设计输入

本矩阵只把上述权威设计冻结为可追踪合同，不重新设计功能，不修改既有 Denon Playback Guard、Listening Volume Router、MPD-Server 业务语义或语音状态机内部相对规则。

设计输入固定为：

| 能力 | 设计输入 |
|---|---|
| MPD 音乐权威 | HA `mpd_server` media_player 投影；state / title / artist / album / duration / position / position_updated_at |
| Denon 实体 | `media_player.ke_ting_denon_avr_x1200w` |
| 音乐输出源 | `DENON_MUSIC_SOURCE = CBL/SAT` |
| Duck 上限 | `RECEIVER_DUCK_VOLUME = 0.38` |
| Denon 状态 | state / volume_level / source / sound_mode / mute / availability |
| S3 response playback | `playback_id` + playing / completed / stopped / interrupted / failed |
| 显示基础设施 | ExpressionCoordinator / ScreenPowerGate / 16×16 animation / CJK scrolling / TTL / SPP desired-display replay |

## 2. 合同状态标记

- **HARD BOUNDARY**：实现阶段不得静默改变的权威或禁止边界。
- **DECIDED**：V1 已确定的具体行为。
- **REUSED**：必须复用现有能力，不复制第二套状态机、协议或业务权威。
- **HARD ACCEPTANCE**：后续必须通过的用户可见验收行为。
- **HARD PERFORMANCE**：不得用轮询、逐帧网络推送或无界重试破坏。
- **NON-REGRESSION**：不得破坏已有 Denon / MPD / voice / display 合同。
- **V1 SCOPE**：首版明确包含或明确不包含的能力。

## 3. 权威、职责与禁止边界

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C001 | MPD-Server 仍是音乐业务唯一权威 | Song、Queue、Playback、AutoPlay、position 均由既有 MPD-Server/HA integration 决定。 | HARD BOUNDARY |
| TMPD-C002 | Denon HA 实体是功放设备状态来源 | power、source、sound mode、主音量只看 Denon HA 实体真实状态。 | HARD BOUNDARY |
| TMPD-C003 | Tivoo 不建立第二份音乐/功放业务权威 | 新组件只能消费 HA 状态和维护显示/临时 Duck ownership。 | HARD BOUNDARY |
| TMPD-C004 | MusicDisplayObserver 只观察不控制播放链 | 不调用 MPD mutation，不调用 Denon power/source/mode，不改 Queue/AutoPlay。 | HARD BOUNDARY |
| TMPD-C005 | ReceiverVolumeDuck 唯一允许的设备 mutation 是 Denon `media_player.volume_set` | Duck 与恢复不得调用其它 Denon service。 | HARD BOUNDARY |
| TMPD-C006 | Duck 不 pause/resume MPD | 唤醒、follow-up、恢复都不得改变 MPD playback。 | HARD BOUNDARY |
| TMPD-C007 | Duck 不控制 Denon power/source/sound mode | 不 turn_on/turn_off，不切 source，不切 sound mode。 | HARD BOUNDARY |
| TMPD-C008 | Duck 不使用 mute/unmute | 38% 主音量上限是唯一背景声处理策略。 | HARD BOUNDARY |
| TMPD-C009 | 不直连 MPD-Server 私有接口或 MPD 6600 | 显示层只使用现有 HA 投影状态。 | HARD BOUNDARY |
| TMPD-C010 | 不直连 Denon 私有协议 | 所有临时音量 mutation 只走 HA 标准 media_player service。 | HARD BOUNDARY |
| TMPD-C011 | 不新增固定网络轮询 | MPD/Denon 状态由 HA 事件驱动；本地 timer 只负责进度格跨界。 | HARD PERFORMANCE |
| TMPD-C012 | 显示不一致不得反向修设备 | wrong source / off / unavailable 只影响显示，不调用 Playback Guard 抢回链路。 | HARD BOUNDARY |
| TMPD-C013 | 既有 Denon 集成合同继续有效 | 本矩阵只新增 passive display、volume overlay、ReceiverVolumeDuck，不重写 DAVR 合同。 | NON-REGRESSION |
| TMPD-C014 | 语音状态机内部规则保持不变 | 只在现有 Coordinator 中增加新 intent 层级，不重写 wake/listening/thinking/tool/speaking/follow-up 内部关系。 | NON-REGRESSION |

## 4. 音乐常驻显示联合状态合同

定义：

```text
receiver_music_path_active =
    denon.state == "on"
    AND denon.source == "CBL/SAT"
```

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C015 | Playing 常驻条件唯一 | MPD=playing 且 receiver_music_path_active 才显示 MUSIC_PLAYBACK(playing)。 | HARD ACCEPTANCE |
| TMPD-C016 | Paused 常驻条件唯一 | MPD=paused 且 receiver_music_path_active 才显示 MUSIC_PLAYBACK(paused)。 | HARD ACCEPTANCE |
| TMPD-C017 | DIRECT 不是显示门槛 | sound_mode 改变不得单独撤销音乐常驻层。 | HARD BOUNDARY |
| TMPD-C018 | Denon off 清除音乐常驻层 | 即使 MPD playing/paused 也不得继续显示播放/暂停。 | HARD ACCEPTANCE |
| TMPD-C019 | Denon wrong source 清除音乐常驻层 | source != CBL/SAT 时不得把 MPD 进度等价为当前真实听音链。 | HARD ACCEPTANCE |
| TMPD-C020 | Denon unavailable/unknown/missing fail-closed | 清除 MUSIC_PLAYBACK，不沿用旧 source/state 猜测。 | HARD BOUNDARY |
| TMPD-C021 | MPD unavailable/unknown/unrecognized fail-closed | 清除 MUSIC_PLAYBACK，不沿用旧 playback/position 猜测。 | HARD BOUNDARY |
| TMPD-C022 | 联合状态对 MPD 与 Denon 双向事件响应 | 任一实体变化都必须重新计算 playing/paused/none。 | DECIDED |
| TMPD-C023 | Denon 切入 CBL/SAT 可建立现有 MPD 状态对应常驻层 | 已 playing→播放画面；已 paused→暂停画面。 | HARD ACCEPTANCE |
| TMPD-C024 | Denon 切出 CBL/SAT 立即撤销常驻层 | 不等待下一次 MPD snapshot。 | HARD ACCEPTANCE |
| TMPD-C025 | MPD 恢复可用按最新 snapshot 重建 | 只恢复最新 playing/paused/none，不补造离线期间历史状态。 | DECIDED |
| TMPD-C026 | Passive observer 不升级为语音错误 | 纯显示链 unavailable/wrong source 不主动播报错误。 | HARD BOUNDARY |

## 5. 播放进度合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C027 | 进度固定为 16 档 | `floor(position / duration * 16)`，最终 clamp 到 0..16。 | DECIDED |
| TMPD-C028 | Playing timer 只在完整有效条件成立时存在 | playing + active path + duration>0 + position/updated_at 有效。 | HARD BOUNDARY |
| TMPD-C029 | timer 只计算下一格时间 | 不通过 timer 请求 MPD，不读取 Denon，不做每秒刷新。 | HARD PERFORMANCE |
| TMPD-C030 | 新权威 snapshot 重新校准 timer | 新 position 到达时替换旧 timer，不能让旧插值继续漂移。 | DECIDED |
| TMPD-C031 | Paused 不插值 | 使用最近一次权威 position 计算静态格，暂停期间不前进。 | HARD ACCEPTANCE |
| TMPD-C032 | duration/position 无效不伪造 0% | 仍可显示唱片/暂停主体，进度区保持空白或无填充。 | HARD BOUNDARY |
| TMPD-C033 | 条件失效立即 cancel progress timer | pause/off/wrong source/unavailable/unload 后不得遗留推进 timer。 | HARD PERFORMANCE |
| TMPD-C034 | 高优先级覆盖结束后使用最新状态重建 | 语音结束恢复 MUSIC_PLAYBACK 时显示最新进度，不回放旧帧。 | HARD ACCEPTANCE |

## 6. 切歌提示合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C035 | Track announcement 只由歌曲 identity 变化触发 | source 切换、pause/resume、reload 本身都不是切歌。 | HARD BOUNDARY |
| TMPD-C036 | 切歌提示需要真实音乐输出链 | identity 变化时 Denon on+CBL/SAT，且 MPD 已 playing 或随后进入 playing。 | DECIDED |
| TMPD-C037 | 文本固定格式 | 只显示 `正在播放：<media_title>`。 | DECIDED |
| TMPD-C038 | 不显示箭头、歌手或专辑 | V1 不扩展提示内容。 | V1 SCOPE |
| TMPD-C039 | 同曲 pause→resume 不重复提示 | identity 未变不得再次 announcement。 | HARD ACCEPTANCE |
| TMPD-C040 | HA/Tivoo reload 不补发当前曲提示 | 启动只建立 baseline。 | HARD ACCEPTANCE |
| TMPD-C041 | Denon 仅切回 CBL/SAT 不伪造切歌 | 当前曲未变则只恢复常驻画面。 | HARD ACCEPTANCE |
| TMPD-C042 | 语音覆盖期间不缓存过时 announcement | 若提示被 active voice 完全覆盖，语音结束后不得补播。 | HARD BOUNDARY |
| TMPD-C043 | V1 identity 使用轻量可见元数据 dedupe key | 可由 title/artist/album/duration 等组合；只用于提示去重，不参与播放控制。 | DECIDED |
| TMPD-C044 | announcement 只滚动一次 | 复用现有 CJK scrolling renderer，不建文字队列、不循环。 | DECIDED |
| TMPD-C045 | 语音期间仍更新基础歌曲/播放状态 | 只抑制过时提示，不冻结 MUSIC_PLAYBACK 的最新底层 snapshot。 | DECIDED |

## 7. 全局 Denon 音量提示合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C046 | 所有真实有效 volume_level 变化都可触发提示 | 不依赖 MPD state、Denon source 或命令来源。 | HARD ACCEPTANCE |
| TMPD-C047 | 提示 TTL 固定 1.5 秒 | 显示像素音响/扬声器图标 + 当前整数百分比。 | DECIDED |
| TMPD-C048 | 数字为 0..100 一次性静态显示 | 不滚动；100 必须完整可见。 | DECIDED |
| TMPD-C049 | observer 启动只建 volume baseline | 初始化不得弹一次音量提示。 | HARD ACCEPTANCE |
| TMPD-C050 | unavailable/unknown→available 只重建 baseline | 恢复连接本身不算用户调音量。 | HARD BOUNDARY |
| TMPD-C051 | 仅有效数字→不同有效数字触发 | 无效值、相同值不触发。 | HARD BOUNDARY |
| TMPD-C052 | state/source/sound_mode 单独变化不触发 | 音量提示只由 volume_level 变化驱动。 | DECIDED |
| TMPD-C053 | mute 变化不在本设计范围 | 不新增 mute 专用提示。 | V1 SCOPE |
| TMPD-C054 | 连续调节只保留最新值 | 1.5 秒内新值覆盖旧值并重新开始 TTL，不排队旧数字。 | HARD ACCEPTANCE |
| TMPD-C055 | 被语音覆盖时 TTL 仍按真实时间流逝 | 语音结束后不补播已过期旧音量。 | HARD BOUNDARY |
| TMPD-C056 | ScreenPowerGate off 时不点亮屏幕 | 音量变化不得绕过息屏 gate。 | HARD BOUNDARY |
| TMPD-C057 | Duck 与恢复造成的真实音量变化仍进入同一 observer | 不建立 Duck 专用第二套 volume UI。 | REUSED |
| TMPD-C058 | 最终恢复若发生在语音显示退出后可正常显示 | 仍遵守同一全局 volume overlay 合同。 | DECIDED |

## 8. ReceiverVolumeDuck 建立与 38% 上限合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C059 | 只在 confirmed wake 建立 Duck ownership | VAD、speech candidate、未确认 wake 不得 Duck。 | HARD ACCEPTANCE |
| TMPD-C060 | Duck 与 MPD 完全解耦 | MPD playing/paused/offline 都不决定是否 Duck。 | HARD BOUNDARY |
| TMPD-C061 | Duck 与 Denon source/sound_mode 解耦 | 电视、Apple TV、DAC 等任意输入，只要 Denon on+有效 volume 都适用。 | HARD ACCEPTANCE |
| TMPD-C062 | 唤醒时先读取 Denon 真实 state+volume | 只有 on 且 volume_level 为 0.0..1.0 有效数字才可记录 restore。 | HARD BOUNDARY |
| TMPD-C063 | restore_volume 初值等于唤醒时真实音量 | 不猜值、不使用配置默认值。 | DECIDED |
| TMPD-C064 | Duck 上限固定为 0.38 | `duck_volume = min(restore_volume, 0.38)`。 | HARD BOUNDARY |
| TMPD-C065 | 只有当前音量 >38% 才调用一次 volume_set(0.38) | 正常首次 Duck 不重复写。 | HARD ACCEPTANCE |
| TMPD-C066 | 当前音量 <=38% 绝不反向升到 38% | 20%/30% 保持原值。 | HARD ACCEPTANCE |
| TMPD-C067 | <=38% 时仍保留 session ownership | 后续会话中外部音量变化仍受同一 38% 上限规则约束。 | DECIDED |
| TMPD-C068 | 唤醒时 Denon off/unavailable/unknown/missing/volume invalid 不动作 | 不 turn_on、不猜音量、不改 source/mode。 | HARD BOUNDARY |
| TMPD-C069 | 会话中 Denon 后续变 on 时可延迟建立 Duck | 首次得到 on+有效 volume 后记录 restore，并按 38% 上限处理。 | HARD ACCEPTANCE |
| TMPD-C070 | volume_set(0.38) 失败不得假装已 Duck | 不循环重试；未成功造成临时降音则不得制造虚假恢复义务。 | HARD BOUNDARY |
| TMPD-C071 | Duck ownership 是会话级而非单个模型回复级 | follow-up 与 successor turn 可在同一有效会话中连续持有。 | HARD BOUNDARY |

## 9. Duck 期间外部音量意图合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C072 | 必须区分组件自身写入与外部真实变化 | 使用 HA Context 或等价 pending-write 标识，不得靠数值猜测来源。 | HARD BOUNDARY |
| TMPD-C073 | 外部新音量成为最新 restore_volume | 遥控器、Denon App、HA、其它自动化等入口均视为用户/外部最新意图。 | HARD ACCEPTANCE |
| TMPD-C074 | 外部新值 >38% 时再次压回 38% | 先记录 restore=new value，再执行一次 volume_set(0.38)。 | HARD ACCEPTANCE |
| TMPD-C075 | 外部新值 <=38% 时保持该值 | 不把它提高到 38%。 | HARD ACCEPTANCE |
| TMPD-C076 | 最终恢复使用最新 restore_volume | 不恢复已被用户明确否定的唤醒初始值。 | HARD BOUNDARY |
| TMPD-C077 | 自己的 Duck 写回不得覆盖 restore_volume 为 38% | own-write 回报只用于确认实际结果/duck_observed_volume。 | HARD ACCEPTANCE |
| TMPD-C078 | 自己的 restore 写回不得再次解释为外部用户意图 | 避免形成错误 ownership 循环。 | HARD BOUNDARY |

## 10. S3 真实播放生命周期与最终恢复合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C079 | 恢复判断绑定当前 response playback_id | 只接受本轮/当前 ownership 对应的 S3 AUDIO_STATE。 | HARD BOUNDARY |
| TMPD-C080 | 本地 HA TTS、local ACK、Qwen response 共用同一恢复边界 | 不各自建立一套完成判定。 | REUSED |
| TMPD-C081 | `playing` 只证明 S3 已实际开始发声 | 不触发恢复。 | DECIDED |
| TMPD-C082 | matching `completed` 且不进入 follow-up 时允许恢复 | 物理播完是正常单轮恢复边界。 | HARD ACCEPTANCE |
| TMPD-C083 | `TTS_END` / Qwen response complete 不是恢复条件 | 上层逻辑完成不得早于 S3 物理播完恢复。 | HARD BOUNDARY |
| TMPD-C084 | ready/follow-up prompt completion 不是最终 response completion | PromptSoundPlayer 生命周期不得误释放 Duck。 | HARD ACCEPTANCE |
| TMPD-C085 | response completed 后进入 follow-up 时继续 Duck | 不先恢复再重新压低。 | HARD ACCEPTANCE |
| TMPD-C086 | stopped/interrupted/failed 不在事件瞬间恢复 | 交给 successor turn 或 session/turn final cleanup 收口。 | HARD BOUNDARY |
| TMPD-C087 | 新 turn 接管旧 response 时继承同一 Duck ownership | 禁止出现 restore→立即 Duck 的音量跳变。 | HARD ACCEPTANCE |
| TMPD-C088 | 没有 response playback 也必须最终清理 ownership | 播音前结束/无 response 时不能永久留下临时降音。 | HARD ACCEPTANCE |
| TMPD-C089 | 最终清理最多恢复一次 | 仅当本组件确实造成过临时降音且当前可安全恢复。 | HARD BOUNDARY |
| TMPD-C090 | 正常最终恢复只调用 volume_set(latest restore_volume) | 不操作 power/source/sound_mode/MPD。 | HARD BOUNDARY |
| TMPD-C091 | 恢复时 Denon 已 off 则取消恢复 | 不为了恢复自动开机。 | HARD BOUNDARY |

## 11. Denon 掉线与一次性 pending_restore 合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C092 | 只有本组件已成功造成临时降音后才可能建立 pending_restore | pending 不是一般命令重试队列。 | HARD BOUNDARY |
| TMPD-C093 | 掉线时保存 pending_restore + latest restore_volume + duck_observed_volume | duck_observed_volume 使用 HA 最后实际回报值。 | DECIDED |
| TMPD-C094 | duck_observed_volume 不死写 0.38 | 保存 Duck 后 HA 实际回报值；设备原生步进量化已包含在该真实基线中。 | HARD BOUNDARY |
| TMPD-C095 | integration 正常运行时只监听实体重新可用事件 | 不定时轮询、不 retry loop。 | HARD PERFORMANCE |
| TMPD-C096 | pending restore 重连条件全部满足才执行 | Denon on + 当前 volume 有效 + 与 duck_observed_volume 相同 + pending=true；只容忍显著小于一个真实 Denon 音量档位的浮点表示误差，不容忍一个实际音量步进差异。 | HARD BOUNDARY |
| TMPD-C097 | 合法重连只恢复一次 | volume_set(restore_volume) 成功或失败后都清除本次 pending ownership。 | HARD ACCEPTANCE |
| TMPD-C098 | 重连时 Denon off 取消 pending | 不自动 turn_on。 | HARD BOUNDARY |
| TMPD-C099 | 重连时音量偏离 duck_observed_volume 取消 pending | 除极小浮点表示误差外，哪怕只改变一个真实 Denon 音量步进也视为用户/设备侧已有新意图，不覆盖。 | HARD ACCEPTANCE |
| TMPD-C100 | 重连时已有新的有效外部音量意图取消 pending | 旧恢复意图不得覆盖新状态。 | HARD BOUNDARY |
| TMPD-C101 | restore volume_set 失败最多一次 | 不循环重试，不改 power/source 作为补救。 | HARD BOUNDARY |
| TMPD-C102 | MPD-Server 掉线不影响 ReceiverVolumeDuck | Duck/pending 只依赖 Denon HA 状态。 | HARD BOUNDARY |
| TMPD-C103 | integration 真正 unload 不持久化 pending 队列 | reload 后不得继承旧会话恢复任务。 | HARD BOUNDARY |

## 12. ExpressionCoordinator、优先级与 16×16 画面合同

建议可见优先级固定为：

```text
ERROR
  ↓
active voice lifecycle
  ↓
RECEIVER_VOLUME
  ↓
EXPLICIT_CONTENT
  ↓
TRACK_ANNOUNCEMENT
  ↓
MUSIC_PLAYBACK
  ↓
IDLE
```

ScreenPowerGate 高于以上全部可见内容。

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C104 | 所有新增显示必须进入现有 ExpressionCoordinator | 不建立平行显示状态机。 | HARD BOUNDARY |
| TMPD-C105 | ScreenPowerGate 始终最高 | gate off 时任何音乐/音量 intent 都不得点亮屏幕。 | HARD BOUNDARY |
| TMPD-C106 | ERROR 高于新增显示 | 既有错误提示不能被音乐层覆盖。 | NON-REGRESSION |
| TMPD-C107 | 核心 active conversation lifecycle states 高于全部本设计新增可见层 | 明确包括 WAKE_CONFIRMED / SPEAKING / TOOLUSE / THINKING / ACTIVE_LISTENING / FOLLOWUP_WAIT；新增层不得插入这些状态之间；AI_MOOD 保持现有相对优先级，不因本功能抬高到 EXPLICIT_CONTENT 之上。 | HARD ACCEPTANCE |
| TMPD-C108 | RECEIVER_VOLUME 高于非语音普通内容 | 非 voice 时全局音量提示可覆盖音乐常驻层。 | DECIDED |
| TMPD-C109 | 用户明确持久/显式显示高于 track/music | 自动音乐 UI 不抢占用户明确显示。 | HARD BOUNDARY |
| TMPD-C110 | TRACK_ANNOUNCEMENT 高于 MUSIC_PLAYBACK | announcement 完成/过期后回落到最新常驻状态。 | DECIDED |
| TMPD-C111 | MUSIC_PLAYBACK 高于 IDLE | 联合状态成立时常驻显示。 | DECIDED |
| TMPD-C112 | Playing 使用 Tivoo 本地多帧循环 | 3~4 帧旋转感由已下发 animation 本地循环，不逐帧网络推送。 | HARD PERFORMANCE |
| TMPD-C113 | Paused 为静态大号Ⅱ + 同一进度条 | 暂停时不得继续旋转动画。 | HARD ACCEPTANCE |
| TMPD-C114 | V1 不做假实时频谱 | 不根据麦克风/PCM生成视觉频谱。 | V1 SCOPE |
| TMPD-C115 | SPP 重连复用 desired-display replay | observer 不感知 raw SPP，不自行重发协议帧。 | REUSED |

## 13. 启动、重载与 unload 合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C116 | 启动发现唯一有效 MPD media_player | 复用现有 local music platform/registry 发现原则，不硬编码最终 MPD entity_id。 | REUSED |
| TMPD-C117 | 启动读取 Denon 并建立 volume baseline | 不因初始化触发 volume overlay。 | HARD ACCEPTANCE |
| TMPD-C118 | 启动立即按 MPD+Denon 最新状态建立常驻层 | playing/paused/none 与真实 snapshot 一致。 | HARD ACCEPTANCE |
| TMPD-C119 | 启动不补发当前曲 track announcement | 当前曲只作为 identity baseline。 | HARD ACCEPTANCE |
| TMPD-C120 | 找不到唯一 MPD entity 时音乐显示关闭并进入 late binding | 不猜其它 media_player；Denon 全局 volume overlay 仍独立工作；启动时未找到不得永久固化为本次 Tivoo 生命周期结果。 | HARD BOUNDARY |
| TMPD-C121 | MPD late binding 必须事件驱动 | Tivoo 与 mpd_server 无 manifest 加载顺序保证；通过 HA entity registry/state lifecycle 或等价事件重新执行唯一实体发现，禁止固定 timer/周期扫描。 | HARD PERFORMANCE |
| TMPD-C122 | late binding 成功只按当前 snapshot 建立状态 | 后续出现唯一合法 MPD entity 时自动绑定、建立 identity baseline 和 playing/paused/none；不补发初始化/离线期间切歌提示。 | HARD ACCEPTANCE |
| TMPD-C123 | 已绑定 MPD entity 失效时回到 late binding | entity 被移除/注销或候选不再唯一时立即解绑、清除 MUSIC_PLAYBACK、fail-closed，等待后续事件重新发现。 | HARD BOUNDARY |
| TMPD-C124 | integration unload 时若当前可安全恢复则最多尝试一次 | 仅回收本组件造成的临时 Duck。 | HARD BOUNDARY |
| TMPD-C125 | unload 时 Denon off/状态不可信不得开机、重试或猜音量 | 直接释放当前运行期 ownership。 | HARD BOUNDARY |
| TMPD-C126 | 正常运行中的临时 unavailable 可转 pending；真正 unload 不新建持久恢复队列 | 区分 runtime reconnect 与组件生命周期结束。 | HARD BOUNDARY |
| TMPD-C127 | unload 必须注销 MPD/Denon listener | 不留重复 observer。 | HARD ACCEPTANCE |
| TMPD-C128 | unload 必须 cancel progress timer | reload 后不能存在旧 timer。 | HARD ACCEPTANCE |
| TMPD-C129 | unload 必须 clear 本设计拥有的临时/常驻 intents | 不残留旧显示。 | HARD ACCEPTANCE |
| TMPD-C130 | unload 必须清除 Duck ownership | reload 后不得继承旧会话。 | HARD ACCEPTANCE |
| TMPD-C131 | reload 不产生虚假 track/volume 提示 | 只按最新状态重建 baseline 与常驻层。 | HARD ACCEPTANCE |

## 14. Fail-closed 与非目标合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TMPD-C132 | MPD entity unavailable/未知 state 时显示 fail-closed | 不猜测 playing/paused。 | HARD BOUNDARY |
| TMPD-C133 | Denon missing/unavailable/unknown/source 缺失/wrong source 时显示 fail-closed | 清除音乐常驻层。 | HARD BOUNDARY |
| TMPD-C134 | Duck 前 Denon 状态或音量不可信时 fail-safe no-op | 不发任何设备 mutation。 | HARD BOUNDARY |
| TMPD-C135 | observer 故障不得转化成播放控制动作 | 显示功能失败不能修改真实 MPD/Denon 播放链。 | HARD BOUNDARY |
| TMPD-C136 | 已有控制请求错误反馈继续复用现有 Denon 设计 | 本矩阵不复制第二套错误语音/ERROR UI。 | REUSED |
| TMPD-C137 | 不修改 MPD-Server 后端 | 本功能不新增 MPD API/状态权威。 | V1 SCOPE |
| TMPD-C138 | 不新增专辑封面、歌词逐句同步、mute UI、Zone2 | 这些均不属于本设计。 | V1 SCOPE |
| TMPD-C139 | 不绑定 MPD hardware volume 与 Denon master volume | 两套音量继续独立。 | HARD BOUNDARY |
| TMPD-C140 | 不因纯显示状态不一致修改真实播放状态 | 显示观察始终只读。 | HARD BOUNDARY |

## 15. 后续实施的硬验收门禁

以下门禁是合同验收类别，不是实施步骤。

| 门禁 | 后续必须证明 |
|---|---|
| MUSIC-STATE | 手动/语音/其它入口触发 MPD 后，playing/paused 只在 Denon on+CBL/SAT 时常驻；source/off/unavailable 双向变化立即建立/撤销。 |
| PROGRESS | 16 格进度只由最新 authoritative position 插值；paused 不前进；无效 duration/position 不伪造 0%；无固定轮询。 |
| TRACK | AutoPlay/手动/语音切歌均一次 announcement；pause→resume、reload、单纯 source 切回不重复；voice 覆盖后不补旧提示。 |
| VOLUME-OVERLAY | 任意入口 Denon 音量真实变化显示 1.5 秒；初始化/重连 baseline 不触发；连续变化只显示最新；息屏不点亮。 |
| DUCK-ENTRY | 未 confirmed wake 不 Duck；on+50% 只一次 set 38%；on+25% 不升音量；off/unavailable/invalid 不开机、不猜值。 |
| DUCK-GLOBAL | Denon source/sound_mode 任意时规则一致；MPD offline/切歌/pause/resume 不改变 Duck 行为。 |
| DUCK-EXTERNAL-VOLUME | 38→60 记录 restore=60 并再压 38，最终恢复 60；38→20 保持 20，最终不跳回旧高音量；own-write 不污染 restore。 |
| PLAYBACK-OWNERSHIP | local TTS、local ACK、Qwen 都以匹配 response playback_id 的真实 S3 生命周期收口；TTS_END/Qwen logical complete/prompt complete 不提前恢复。 |
| FOLLOW-UP | follow-up 窗口与 successor turn 连续持有 Duck；interrupted/stopped 不制造 restore→re-duck 跳变；最终会话只恢复一次。 |
| FAILURE-CLEANUP | 无 response playback、播放失败、会话提前结束都不会永久留下临时降音；restore 不碰 power/source/mode。 |
| PENDING-RESTORE | Duck 后 Denon 掉线建立一次 pending；重连必须仍为记录的实际 Duck 回报值，只容忍浮点误差而不容忍一个真实音量步进；已变化则取消，不覆盖用户新意图；无 retry loop。 |
| MPD-LATE-BINDING | Tivoo 先于 MPD 实体加载时先 fail-closed，后续通过 HA 事件自动绑定；实体被移除/候选不唯一时自动解绑并等待，不做周期扫描。 |
| RELOAD | integration unload 当前可执行时最多一次恢复；listeners/timer/intents/ownership 全部清理；reload 不继承旧 pending/会话、不造假提示。 |
| PRIORITY | WAKE_CONFIRMED/SPEAKING/TOOLUSE/THINKING/ACTIVE_LISTENING/FOLLOWUP_WAIT 覆盖 volume/track/music；AI_MOOD 保持既有相对优先级；volume 覆盖普通音乐层；ScreenPowerGate off 始终最高。 |
| PERFORMANCE | 无 MPD/Denon 固定网络轮询、无逐帧 SPP 推送、无恢复重试循环。 |
| NON-REGRESSION | MPD Queue/AutoPlay/Playback、Denon Playback Guard、Listening Volume Router、现有 voice lifecycle 与错误反馈合同保持原语义。 |

## 16. 结论

本功能固定为两条彼此解耦但共享 Denon HA 状态的新增职责：

```text
MPD HA snapshot + Denon HA state
        -> MusicDisplayObserver
        -> ExpressionCoordinator
        -> Tivoo 16×16 display

confirmed wake + Denon HA volume + matching S3 response playback
        -> ReceiverVolumeDuck
        -> media_player.volume_set only
        -> final/pending one-shot restore
```

任何后续计划和实现都必须从本矩阵与权威设计共同推导；不得把显示观察升级成播放控制，也不得把 ReceiverVolumeDuck 扩大成通用 Denon 状态机。
