# Denon AVR-X1200W 音乐输出接入与音量路由合同矩阵

日期：2026-12-01
分支：feature/denon-avr-integration
上位设计：docs/superpowers/specs/2026-11-30-denon-avr-mpd-output-integration-design.md
上位设计提交：432d7c6 docs: refine Denon failure feedback design
状态：V1 规范合同；本文只冻结边界、接口语义与验收门禁，不实施代码、不部署、不修改 MPD-Server。

## 1. 适用范围与真实基线

本矩阵用于后续实现 Denon Playback Guard、Listening Volume Router、HA 本地音量快速路径、Qwen/Assist MCP 专用音量工具、错误语音反馈与 Tivoo error 显示。

合同依据包括：

- 最新 Denon AVR-X1200W 音乐输出接入与音量路由设计；
- 当前 main 已有的 mpd_server HA integration 及其既有合同；
- 当前 Tivoo local-first → Qwen fallback、TTS、显示状态机与 Control Center 合同；
- 当前 HA Denon AVR 实体及标准 media_player 能力；
- 当前 Frontend MCP 的逐工具 enabled / timeoutMs / maxResultBytes / maxCallsPerTurn 配置能力。

本矩阵不重新设计 MPD-Server，不把待实机测量的 timeout/步进参数冒充已验证事实，也不扩大到 feature/tivoo-autonomous-workflows。

### 1.1 已确认的关键真实接口

| 能力 | 当前真实接口/事实 |
|---|---|
| Denon 实体 | media_player.ke_ting_denon_avr_x1200w |
| Denon 平台/型号 | denonavr / AVR-X1200W |
| Denon 可读事实 | state、volume_level、is_volume_muted、source、sound_mode、dynamic_eq、availability |
| Denon 控制 | media_player.turn_on / turn_off / volume_set / volume_up / volume_down / volume_mute / select_source / select_sound_mode |
| 音乐输入 | source_list 已确认含 CBL/SAT |
| 声场模式 | sound_mode_list 已确认含 DIRECT |
| MPD 标准实体 | media_player.mpd_server |
| MPD 播放 Tools | mpd_server__play_song / play_collection / random_library_play |
| 本地音乐快速路径 | 下一首 / 上一首 / 暂停 / 继续播放 → standard media_player service |
| 当前歧义音量 Tools | media_player__HassSetVolume / HassSetVolumeRelative / tivoo__SetVolume |
| 本地动态 TTS | _async_run_local_tts → PipelineStage.TTS only → TtsResourceManager → TTS_PLAY |
| Qwen Tool failure | tool.call status=failed 后可继续生成最终错误总结音频 |
| Tivoo error 视觉资产 | 现有 16×16 error 警告动画可复用 |

### 1.2 固定部署目标

V1 固定：

~~~text
DENON_ENTITY_ID        = media_player.ke_ting_denon_avr_x1200w
DENON_MUSIC_SOURCE     = CBL/SAT
DENON_MUSIC_SOUND_MODE = DIRECT
LISTENING_RELATIVE_DEFAULT_PERCENT = 5
~~~

前三项必须集中定义，不在多个调用点散落硬编码。Listening Volume relative 的默认幅度统一为 5%；显式 `amount_percent` 覆盖默认值，receiver/Tivoo 共享同一百分比语义。

## 2. 合同状态标记

- HARD BOUNDARY：实现阶段不得静默改变。
- DECIDED：V1 已确定行为。
- REUSED：必须复用现有能力，不复制第二套实现。
- VERIFIED FACT：已由当前真实代码/接口核对。
- V1 SCOPE：首版公开能力范围。
- PREFLIGHT：架构已冻结，但数值/时序需实施前实机测量。
- HARD ACCEPTANCE：必须通过的验收行为。
- HARD PERFORMANCE：性能/时序边界，不得用轮询、重复读写或无界等待破坏。
- NON-REGRESSION：不得破坏既有链路。

## 3. 权威、职责与禁止边界

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C001 | MPD-Server 仍是音乐业务唯一权威 | Library、Search、Queue、Playback、AutoPlay、History、DAC output、MPD hardware volume、recovery/reconciliation 均由 MPD-Server 决定。 | HARD BOUNDARY |
| DAVR-C002 | Denon 只负责实际听音链路 | Denon 只拥有 power、source、sound mode、receiver volume；不得接管歌曲/Queue/AutoPlay。 | HARD BOUNDARY |
| DAVR-C003 | Tivoo integration 只拥有语音路由与反馈 | 本地 matcher、Listening Volume Router、Tivoo last-volume cache、专用 volume Tools、失败语音/显示接线属于 Tivoo。 | DECIDED |
| DAVR-C004 | Qwen 只负责语义提取 | Qwen 决定点什么、next/previous、音量 up/down/absolute、用户是否显式点名设备；不拥有 Denon state machine。 | HARD BOUNDARY |
| DAVR-C005 | 不修改 MPD-Server 后端 | 本分支不改 MPD-Server Queue/Playback/AutoPlay/API 核心。 | HARD BOUNDARY |
| DAVR-C006 | 不直连 MPD 6600 | Denon 接入不得新增 MPD protocol client 或绕过现有 mpd_server HA integration。 | HARD BOUNDARY |
| DAVR-C007 | Denon 只经 HA 标准服务控制 | 不直接调用 denonavr 私有协议、Telnet、HTTP 或 Python 库。 | HARD BOUNDARY |
| DAVR-C008 | 仅 explicit stop 可自动关功放 | 播放失败、队列结束、普通 pause、会话结束均不自动 turn_off；明确 stop 在 MPD pause 成功后可按当前 Denon state 最多 turn_off 一次。 | HARD BOUNDARY |
| DAVR-C009 | 不做周期 Denon 健康轮询 | 只在显式播放动作或音量 auto 判定时读取必要状态。 | HARD PERFORMANCE |
| DAVR-C010 | 不抢回用户手动状态 | 非显式音乐动作发生 source/mode 改变时，不自动切回 CBL/SAT/DIRECT。 | HARD BOUNDARY |
| DAVR-C011 | 不在 AutoPlay 自然换曲时检查 Denon | passive state update / AutoPlay progression 不触发 Guard。 | HARD BOUNDARY |
| DAVR-C012 | 不绑定两套音量 | MPD/DAC hardware volume 与 Denon receiver volume 不同步、不镜像。 | HARD BOUNDARY |
| DAVR-C013 | 不用红外作为 fallback | Denon HA 控制失败时不切小爱红外，也不让 Tivoo 播放音乐替代。 | HARD BOUNDARY |
| DAVR-C014 | 不扩大 Denon 功能面 | V1 不做 Zone2、Audyssey 自动切换、Dynamic EQ 策略、mute 语义重构。 | V1 SCOPE |
| DAVR-C015 | 不新增 Tivoo 音量硬件读回协议 | V1 只用 last successful set_volume cache 支持相对音量。 | HARD BOUNDARY |

## 4. Denon Playback Guard 合同

### 4.1 触发边界

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C016 | Guard 只服务显式播放 mutation | 单曲点播、collection 播放、全库随机起播、next、previous、resume/media_play 触发 Guard。 | HARD BOUNDARY |
| DAVR-C017 | 搜索/查询不触发 Guard | search、当前歌曲/Queue 查询不得读取或控制 Denon。 | HARD BOUNDARY |
| DAVR-C018 | pause 不触发 Guard | 暂停只改变 MPD 播放，不准备功放。 | HARD BOUNDARY |
| DAVR-C019 | seek 不触发 Guard | seek 不触发 Denon read/service。 | HARD BOUNDARY |
| DAVR-C020 | MPD hardware volume 不触发 Guard | 原 MPD/DAC 硬件音量路径保持独立。 | HARD BOUNDARY |
| DAVR-C021 | Tivoo TTS/提示音不触发 Guard | 语音回复和提示音播放不得误认为音乐 mutation。 | HARD BOUNDARY |

### 4.2 一次读取与 ready 判定

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C022 | 每次显式 mutation 正常路径只读一次 Denon state | 入口用 hass.states.get(DENON_ENTITY_ID)；不在成功 service 后再 readback。 | HARD PERFORMANCE |
| DAVR-C023 | ready 条件唯一 | state=on 且 source=CBL/SAT 且 sound_mode=DIRECT 才视为 ready。 | DECIDED |
| DAVR-C024 | ready 时零 Denon mutation | 已 ready 时不得发送 turn_on/select_source/select_sound_mode。 | HARD ACCEPTANCE |
| DAVR-C025 | unavailable/unknown/missing 不等于 off | 任一状态不可置信时直接 receiver_unavailable，禁止继续 MPD mutation。 | HARD BOUNDARY |

### 4.3 on 状态的最小准备

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C026 | source 已正确时只补 DIRECT | source=CBL/SAT 且 mode!=DIRECT 时只调用 select_sound_mode(DIRECT)。 | DECIDED |
| DAVR-C027 | source 切换后必须再设 DIRECT | source!=CBL/SAT 时先 select_source(CBL/SAT)，随后无条件 select_sound_mode(DIRECT)。 | HARD BOUNDARY |
| DAVR-C028 | 不用旧 source 的 mode 决定新 source | 切 source 前看到 DIRECT 也不能省略切换后的 DIRECT。 | HARD BOUNDARY |
| DAVR-C029 | on 路径不 turn_on | state=on 时不得发送 turn_on。 | HARD ACCEPTANCE |
| DAVR-C030 | source/mode 成功后不正常 readback | 服务成功即继续，不增加第二次状态读取。 | HARD PERFORMANCE |

### 4.4 off 状态的开机时序

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C031 | waiter 必须先注册 | 先监听目标实体 state_changed→on，再调用 turn_on，避免漏掉快速 on 事件。 | HARD BOUNDARY |
| DAVR-C032 | off 只 turn_on 一次 | V1 不自动重试 turn_on。 | HARD BOUNDARY |
| DAVR-C033 | 不轮询等开机 | 通过已注册 one-shot waiter 等 on；禁止 sleep/poll loop。 | HARD PERFORMANCE |
| DAVR-C034 | off→on 后直接设 source+mode | 到 on 后设置 CBL/SAT，再设置 DIRECT，不依赖关机前属性。 | DECIDED |
| DAVR-C035 | waiter 必须有限超时 | power-on timeout 由实机测量决定；不能无界等待。 | PREFLIGHT |
| DAVR-C036 | listener 必须清理 | 成功、service error、timeout、cancel 都移除 listener。 | HARD BOUNDARY |
| DAVR-C037 | 开机路径正常不二次 readback | on event 已确认后直接继续固定 source/mode 设置。 | HARD PERFORMANCE |

### 4.5 异常、重试与回滚

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C038 | 异常允许一次诊断 readback | turn_on/source/mode service error 或 power-on timeout 时可额外读一次状态，只用于错误归因。 | DECIDED |
| DAVR-C039 | 诊断 readback 不驱动自动重试 | V1 不因第二次读取结果再次发送 service。 | HARD BOUNDARY |
| DAVR-C040 | Guard 失败阻断 MPD mutation | receiver_unavailable / power_on_timeout / source_failed / sound_mode_failed 均不得继续播放 mutation。 | HARD BOUNDARY |
| DAVR-C041 | MPD 失败不回滚 Denon | Denon 已准备后 MPD mutation 失败，保留 power/source/mode，不自动关机或切回。 | HARD BOUNDARY |
| DAVR-C042 | Guard 不做复杂事务 | 不实现跨设备 rollback、补偿事务或状态恢复系统。 | V1 SCOPE |

## 5. MPD HA integration 接入合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C043 | Guard 位于 mpd_server HA mutation boundary | 逻辑集中在 mpd_server 侧 receiver/等价模块，不污染 MPDServerClient。 | DECIDED |
| DAVR-C044 | media_play Guard 在 PLAYING early-return 之前 | 用户显式“继续播放”时即使 MPD 已 PLAYING，也先修复 Denon 输出链路。 | HARD BOUNDARY |
| DAVR-C045 | MPD 已 PLAYING 时可不发 resume | Guard 成功后若 authoritative MPD state 已 PLAYING，media_play 可成功 return，不重复 resume。 | DECIDED |
| DAVR-C046 | next/previous 先 Guard 后 mutation | Denon 未准备成功不得调用 MPD next/previous。 | HARD BOUNDARY |
| DAVR-C047 | 单曲先最小参数校验再 Guard | 无效空 song_id 不应先打开功放；通过输入校验后才 prepare Denon。 | DECIDED |
| DAVR-C048 | collection no-match 在 Guard 前结束 | normalize/build_collection preflight 结果为空时返回 no_match，不开功放。 | HARD BOUNDARY |
| DAVR-C049 | 全库随机无候选在 Guard 前结束 | list/filter/choose AVAILABLE song 先完成；无 candidate 不开功放。 | HARD BOUNDARY |
| DAVR-C050 | HA service 与 MPD LLM Tool 共用 guarded helper | 不允许 service 有 Guard、Tool 直接 client；也不允许两套 Denon 判断。 | HARD BOUNDARY |
| DAVR-C051 | MPD Client 不知道 Denon | MPDServerClient 仍只封装 MPD-Server public API。 | HARD BOUNDARY |
| DAVR-C052 | MPD 原 Queue/AutoPlay 语义不变 | Guard 只发生在 mutation 前，不改 play_song/play_collection/random_library 的业务定义。 | NON-REGRESSION |
| DAVR-C053 | AutoPlay passive progression 不经过 Guard | 由 MPD-Server 内部自然进入下一首时没有额外 receiver service。 | HARD ACCEPTANCE |
| DAVR-C054 | 同一 Context 向下传播 | 能取得 HA Context 的调用必须把同一 Context 传给 Denon service 与对应 HA mutation 记录。 | HARD BOUNDARY |
| DAVR-C055 | Control Center 记录真实 service facts | 用户动作→Denon prepare→MPD mutation 的证据来自 EVENT_CALL_SERVICE/真实事件，不从自然语言推断。 | HARD BOUNDARY |

## 6. Listening Volume Router 合同

### 6.1 目标选择

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C056 | 统一 target 枚举 | target 只允许 auto / receiver / tivoo。 | DECIDED |
| DAVR-C057 | Router 是语音听音音量唯一设备选择器 | 本地 matcher 与 Qwen Tools 均进入同一 Router。 | HARD BOUNDARY |
| DAVR-C058 | auto 每命令只读一次 Denon state | Denon on→receiver；Denon off→Tivoo。 | HARD PERFORMANCE |
| DAVR-C059 | auto unknown/unavailable/missing 明确失败 | 不把不可确认状态当 off，不偷偷改 Tivoo。 | HARD BOUNDARY |
| DAVR-C060 | explicit receiver 不自动开机 | receiver on 执行；off→receiver_off；unknown/unavailable→错误。 | HARD BOUNDARY |
| DAVR-C061 | explicit Tivoo 不读取 Denon | target=tivoo 直接走 Tivoo volume path。 | HARD PERFORMANCE |
| DAVR-C062 | 显式设备优先于 auto | “功放/天龙/音响”固定 receiver；“Tivoo/本体”固定 tivoo。 | HARD BOUNDARY |

### 6.2 Denon 音量

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C063 | Denon relative 使用百分比目标值 | 使用本次已读取 state 的 volume_level +/- amount_percent/100，clamp 0.0..1.0 后 exactly one media_player.volume_set。 | HARD BOUNDARY |
| DAVR-C064 | Denon relative 不重复 state read | target resolution 与相对计算复用同一个 State；volume_level 缺失/非法→receiver_volume_unknown，不猜值、不 fallback Tivoo。 | HARD PERFORMANCE |
| DAVR-C065 | Denon absolute 映射 0..100→0.0..1.0 | 明确百分比调用 media_player.volume_set。 | DECIDED |
| DAVR-C066 | receiver volume service error 不 fallback Tivoo | 目标已经选定后失败即失败。 | HARD BOUNDARY |

### 6.3 Tivoo 音量与缓存

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C067 | Tivoo absolute 复用现有 tivoo.set_volume | 不新增第二个硬件音量协议。 | REUSED |
| DAVR-C068 | last volume 在真实 service 成功边界更新 | 所有成功 tivoo.set_volume 调用均更新 last_tivoo_volume_percent，包括 Router、Control Center、HA 自动化/直接 service。 | HARD BOUNDARY |
| DAVR-C069 | service 失败不得更新 cache | cache 表示 last successful set，不表示期望值。 | HARD BOUNDARY |
| DAVR-C070 | Tivoo relative 使用 last successful value 与 amount | current cache +/- amount_percent，默认 5，clamp 0..100，再调用 tivoo.set_volume。 | DECIDED |
| DAVR-C071 | HA 重启后不猜默认音量 | cache 未知时 relative→tivoo_volume_unknown；不默认 50%。 | HARD BOUNDARY |
| DAVR-C072 | absolute 可建立新基线 | 重启后绝对 set_volume 成功即可恢复 relative 所需 cache。 | DECIDED |
| DAVR-C073 | Tivoo cache 不冒充硬件权威 | 不把 cache 暴露成真实设备读回或用于断言硬件当前状态。 | HARD BOUNDARY |
| DAVR-C074 | Denon/Tivoo 音量互不联动 | 任一目标变化不得同步另一目标。 | HARD BOUNDARY |

## 7. HA 本地语音路由合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C075 | volume quick route 插在 music quick route 后 | 顺序：music quick route→volume quick route→sentence triggers→HA local intents→Qwen fallback。 | DECIDED |
| DAVR-C076 | music/volume matcher 不重叠 | 下一首等音乐动作不能误判成音量，音量短句不能进入音乐 matcher。 | HARD BOUNDARY |
| DAVR-C077 | V1 只匹配高确定性短句 | 只做简单空白、末尾标点、百分号规范化；复杂语义交 Qwen。 | V1 SCOPE |
| DAVR-C078 | matcher 只输出语义结构 | operation=relative_up/relative_down/absolute；target=auto/receiver/tivoo；absolute 带 value，relative 可带 optional amount_percent。 | HARD BOUNDARY |
| DAVR-C079 | matcher 不直接控制设备 | 不调用 Denon/Tivoo service，不读取 Denon state。 | HARD BOUNDARY |
| DAVR-C080 | 本地命中只执行一次动作 | local hit 后不得再创建 Qwen turn 重复执行。 | REUSED |
| DAVR-C081 | 复杂表达保留 Qwen fallback | matcher 未命中不做模糊猜测。 | REUSED |

## 8. Qwen / Assist MCP 合同

### 8.1 专用音量 Tools

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C082 | AdjustListeningVolume 支持百分比幅度 | direction=up/down；target=auto/receiver/tivoo；amount_percent optional integer 1..100，default=5。 | V1 SCOPE |
| DAVR-C083 | 新增 SetListeningVolume | volume=0..100；target=auto/receiver/tivoo。 | V1 SCOPE |
| DAVR-C084 | Qwen 不决定 auto 最终设备 | 未点名设备只传 target=auto，由 Router 读 Denon state。 | HARD BOUNDARY |
| DAVR-C085 | Qwen 不先 GetLiveContext 查功放 | Tool description 不要求/不鼓励额外状态查询。 | HARD BOUNDARY |
| DAVR-C086 | Qwen 不用其它 Tool 复制同一音量动作 | 同一用户动作只调用一个专用 listening-volume Tool。 | HARD BOUNDARY |

### 8.2 Qwen 工具表面

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C087 | Qwen frontend enable 两个专用 volume Tools | 仅在其注册可用后启用。 | DECIDED |
| DAVR-C088 | Qwen frontend disable HassSetVolume | 禁用 media_player__HassSetVolume，避免绕过 Router。 | HARD BOUNDARY |
| DAVR-C089 | Qwen frontend disable HassSetVolumeRelative | 禁用 media_player__HassSetVolumeRelative。 | HARD BOUNDARY |
| DAVR-C090 | Qwen frontend disable tivoo__SetVolume | Qwen 不直接调用 raw Tivoo volume Tool。 | HARD BOUNDARY |
| DAVR-C091 | 底层 HA 能力不删除 | Dashboard、HA 内部、Control Center 仍可使用现有服务；只缩窄 Qwen frontend surface。 | HARD BOUNDARY |

### 8.3 播放 Tools

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C092 | MPD 播放 Tool 名称与语义不变 | play_song/play_collection/random_library_play 保持既有音乐合同。 | NON-REGRESSION |
| DAVR-C093 | 不新增“准备功放”MCP Tool | Denon prepare 是 HA mutation boundary 内部职责。 | HARD BOUNDARY |
| DAVR-C094 | Qwen 不编排 Denon state machine | 禁止 GetLiveContext→turn_on→select_source→select_sound_mode→MPD play 的模型侧流程。 | HARD BOUNDARY |
| DAVR-C095 | 标准 next/previous/unpause 复用实体 Guard | 目标为 media_player.mpd_server 时，HassMediaNext/Previous/Unpause 通过实体方法进入同一 Guard。 | REUSED |


### 8.4 B9.1 explicit stop 与 route deconflict

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C147 | explicit stop 与 pause 分离 | “暂停/暂停播放”只 pause；明确“停止播放音乐/停止音乐/停止播放/别放了/别播了”进入 stop；“停一下”保持 fallback。 | HARD BOUNDARY |
| DAVR-C148 | stop 顺序固定 | 同一 Context 下先 media_pause(MPD)；成功后读 Denon state 一次；on→turn_off once，off→no-op。 | HARD BOUNDARY |
| DAVR-C149 | stop 不扩大音乐语义 | 不清 Queue、不改变 AutoPlay、不 turn_on、不 source/mode、不 retry/rollback；pause 失败不得触碰 Denon power。 | HARD BOUNDARY |
| DAVR-C150 | 新增 StopListeningMusic Tool | Qwen exact raw name `tivoo__StopListeningMusic`，无参数，调用共享 stop helper；temporary pause 不使用。 | V1 SCOPE |
| DAVR-C151 | generic Tivoo volume sentence 禁止 | `TivooSetVolume` 剩余 sentence 必须显式包含 Tivoo device qualifier；未点名设备的复杂音量表达 strict matcher miss 后进入 Qwen/Listening Volume Router。 | HARD BOUNDARY |

## 9. 错误语义、语音与 Tivoo 显示合同

### 9.1 稳定业务错误

| ID | 情况 | 稳定 code | 用户语义 |
|---|---|---|---|
| DAVR-C096 | Denon 状态不可置信 | receiver_unavailable | 功放暂时无法连接 |
| DAVR-C097 | 开机等待超时 | receiver_power_on_timeout | 功放没有成功开机 |
| DAVR-C098 | source service 失败 | receiver_source_failed | 功放输入切换失败 |
| DAVR-C099 | sound mode service 失败 | receiver_sound_mode_failed | 功放模式切换失败 |
| DAVR-C100 | 明确 receiver 音量但功放 off | receiver_off | 功放现在是关闭的 |
| DAVR-C101 | Tivoo relative 无 cache | tivoo_volume_unknown | 我不知道当前本体音量，请直接说调到多少 |
| DAVR-C152 | Denon relative 无合法 volume_level | receiver_volume_unknown | 功放当前音量无法读取 |
| DAVR-C153 | explicit stop 关闭功放失败 | receiver_power_off_failed | 功放关闭失败 |
| DAVR-C102 | MPD preflight no-match | MPD no_match/既有等价错误 | 没有找到可播放的内容 |
| DAVR-C103 | MPD mutation 最终失败 | 保留 MPD 原业务错误；用户层映射 generic playback failure | 播放失败，请稍后再试 |

### 9.2 本地错误语音

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C104 | HA 内部使用结构化失败事实 | Guard/Router 产生稳定 code + user_message；内部可附诊断上下文但不得混入用户播报。 | DECIDED |
| DAVR-C105 | 本地业务失败不再只播 generic failure ACK | 有明确 user_message 时调用 _async_run_local_tts(turn, user_message)。 | HARD BOUNDARY |
| DAVR-C106 | 本地错误语音复用现有 TTS-only Pipeline | PipelineStage.TTS only→TtsResourceManager→async_send_tts_play→S3，不新增播放协议。 | REUSED / VERIFIED FACT |
| DAVR-C107 | 原始异常信息不朗读 | traceback、entity id、HTTP status、私有 URL/token、原始 service exception 不进入 TTS。 | HARD BOUNDARY |

### 9.3 Qwen Tool failure

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C108 | MCP 边界不假设自定义 JSON error 原样穿透 | 内部 code+user_message 在 Tool 边界格式化为稳定安全文本。 | HARD BOUNDARY |
| DAVR-C109 | tool.call failed 的 result 保留安全业务语义 | 例如 receiver_unavailable: 功放暂时无法连接；不得带异常栈。 | DECIDED |
| DAVR-C110 | Frontend MCP 可继续使用现有错误包装 | 即使包装成 frontend_mcp_tool_failed，也不得丢失模型需要表达的安全业务语义。 | REUSED |
| DAVR-C111 | Qwen Tool failure 后继续最终语音 | 普通 MCP 业务失败不是 transport fatal；允许模型生成最终错误总结音频。 | REUSED / VERIFIED FACT |
| DAVR-C112 | Qwen 不编造恢复/重试 | 只忠实表达 Tool 返回事实，不声称“已经恢复”“正在重试”除非真实发生。 | HARD BOUNDARY |

### 9.4 Tivoo error 显示

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C113 | 复用现有 error 16×16 动画 | 不新建 Denon 专用错误素材。 | REUSED / VERIFIED FACT |
| DAVR-C114 | 显示由真实失败事件触发 | 本地用 structured failure；Qwen 用本分支相关 tool.call status=failed；不解析最终回复文字。 | HARD BOUNDARY |
| DAVR-C115 | Qwen error display 不解析 MCP result 文本 | 只判断已知 MPD/listening-volume Tool 的失败事件，避免依赖脆弱文本 schema。 | HARD BOUNDARY |
| DAVR-C116 | failure display 优先于普通 speaking/tooluse | 增加 session-level ERROR/等价 intent，至少高于 SPEAKING/TOOLUSE，避免立即被 music/tooluse 覆盖。 | DECIDED |
| DAVR-C117 | 失败语音终态后释放错误显示 | 正常 TTS/PCM terminal 后结束本轮 failure display。 | DECIDED |
| DAVR-C118 | 失败语音自身失败时仍给短可见反馈 | error 动画保留有限固定 TTL 后回 idle；不增加复杂 TTS retry。 | HARD ACCEPTANCE |
| DAVR-C119 | 成功路径不新增逐步播报 | 不播“功放已打开/输入已切换/模式已切换”等步骤语音。 | HARD BOUNDARY |

## 10. Context、观测、timeout 与并发合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C120 | 同一用户动作保持 Context 关联 | Denon service 与后续 HA/MPD mutation 的可观测事件保持同一 Context/父子关联。 | HARD BOUNDARY |
| DAVR-C121 | Control Center 只展示真实事实 | receiver prepare、MPD mutation、失败原因来自真实 service/tool/lifecycle 事件。 | HARD BOUNDARY |
| DAVR-C122 | Frontend timeout 必须覆盖真实开机预算 | play_song/play_collection/random_library/next/previous/unpause 的 timeoutMs 大于完整 off→on→source→mode→MPD 路径上界。 | PREFLIGHT |
| DAVR-C123 | volume Tools timeout 不盲目放大 | Adjust/SetListeningVolume 根据真实服务时序配置，不沿用过长播放 timeout。 | PREFLIGHT |
| DAVR-C124 | 不为极小概率异常设置超长 timeout | timeout 由 X1200W 实测决定，保持有限。 | HARD PERFORMANCE |
| DAVR-C125 | Denon prepare 使用轻量串行化 | 可用一个进程内 asyncio.Lock 防止并发重复 turn_on/source/mode。 | DECIDED |
| DAVR-C126 | lock 只包 prepare | 不把 MPD mutation 全局串行化。 | HARD BOUNDARY |
| DAVR-C127 | 连续两个 next 仍执行两个 next | 不因 lock 合并、去重用户动作。 | HARD ACCEPTANCE |
| DAVR-C128 | 不做全局事务/复杂去重 | V1 不引入分布式锁、幂等调度器或跨服务事务。 | V1 SCOPE |

## 11. 实施前真实验证与参数冻结

| ID | 必须实测 | 目的 | 状态 |
|---|---|---|---|
| DAVR-C129 | standby 后 media_player.turn_on 是否稳定唤醒 | 确认主控制路径真实可用。 | PREFLIGHT |
| DAVR-C130 | turn_on→entity state=on 的典型/上界时间 | 冻结 power-on waiter timeout。 | PREFLIGHT |
| DAVR-C131 | 刚 on 后立即 select_source(CBL/SAT) 是否稳定 | 确认无需额外固定 sleep。 | PREFLIGHT |
| DAVR-C132 | source 后立即 select_sound_mode(DIRECT) 是否稳定 | 确认固定顺序可直接执行。 | PREFLIGHT |
| DAVR-C133 | HA service blocking 与 state_changed 实际时序 | 验证 listener-first 设计及 timeout。 | PREFLIGHT |
| DAVR-C134 | Denon volume_up/down 单次实际步进 | B0 实测仅作为 B9.1 根因证据；Listening Volume relative 不再采用 native step。 | PREFLIGHT |
| DAVR-C135 | Qwen Frontend 新 Tool 注册/逐工具 enabled | 证明能 enable 专用 Tools、disable 三个 raw volume Tools。 | PREFLIGHT |
| DAVR-C136 | 相关 MCP timeout 实测 | 以 off→ready 最慢正常路径和普通 volume 路径分别冻结配置。 | PREFLIGHT |

PREFLIGHT 只允许调整 timeout、少量等待参数和必要 Tool 配置；若发现核心接口不可用，必须回到设计/合同层，不得在实施中静默改成红外或模型编排方案。

## 12. 场景验收矩阵

### 12.1 播放 / Guard

| 场景 | Denon 期望动作 | MPD 期望动作 | 必须禁止 |
|---|---|---|---|
| on + CBL/SAT + DIRECT，点歌 | 无 Denon service | mutation 1 次 | 二次 readback |
| on + CBL/SAT + 非 DIRECT | select_sound_mode(DIRECT) | 成功后 mutation | turn_on / source 重设 |
| on + 非 CBL/SAT | select_source(CBL/SAT)→select_sound_mode(DIRECT) | 成功后 mutation | 根据旧 mode 省略 DIRECT |
| off，点歌 | listener-first→turn_on→wait on→source→DIRECT | 成功后 mutation | polling / 自动 retry |
| unavailable/unknown/missing | 无副作用，失败 | 不 mutation | 当作 off |
| collection no-match | 无 Denon 动作 | 不 mutation | 无意义开功放 |
| 全库随机无 candidate | 无 Denon 动作 | 不 mutation | 无意义开功放 |
| “继续播放”，MPD 已 PLAYING，Denon off | 仍先准备 Denon | 不必重复 resume | early-return 绕 Guard |
| AutoPlay 自然下一首 | 无 Denon 动作 | MPD-Server 自然推进 | receiver check |
| Denon ready 后 MPD mutation 失败 | Denon 保持 ready | 返回 MPD error | rollback/turn_off |
| “暂停播放” | 无 Denon power 动作 | media_pause 一次 | turn_off |
| “停止播放音乐”，Denon on | pause 成功后 turn_off 一次 | media_pause 一次 | turn_on/retry/queue clear |
| “停止播放音乐”，Denon off | 无 power service | media_pause 一次 | 重复 turn_off/turn_on |

### 12.2 音量

| 用户意图 | Denon 状态 | 目标 | 必须动作 | 必须禁止 |
|---|---|---|---|---|
| “音量调小一点” | on | receiver | current volume_level - 0.05→one volume_set | Tivoo set_volume / native step loop |
| “音量调小一点” | off | tivoo | last cache - 5→set_volume | Denon volume |
| “音量调小一点” | unavailable | error | receiver_unavailable | fallback Tivoo |
| “功放音量调大一点” | on | receiver | current volume_level + 0.05→one volume_set | Tivoo / native step loop |
| “功放音量调大一点” | off | error | receiver_off | 自动 turn_on |
| “Tivoo 音量调小一点” | 任意 | tivoo | cache - 5→set_volume | 读取 Denon |
| “Tivoo 音量调到 40%” | 任意 | tivoo | set_volume(40)，成功更新 cache | 读取 Denon |
| “音响音量调到 40%” | on | receiver | volume_set(0.40) | 自算相对值 |
| Tivoo relative，cache unknown | 任意 | error | tivoo_volume_unknown + 明确语音 | 猜 50% |

### 12.3 错误反馈

| 失败 | 本地语音 | Qwen/MCP | Tivoo 显示 |
|---|---|---|---|
| receiver_unavailable | HA TTS 播“功放暂时无法连接” | safe tool error→Qwen 最终语音 | error |
| power_on_timeout | HA TTS 播“功放没有成功开机” | 同上 | error |
| source_failed | HA TTS 播“功放输入切换失败” | 同上 | error |
| sound_mode_failed | HA TTS 播“功放模式切换失败” | 同上 | error |
| receiver_off（显式音量） | HA TTS 播“功放现在是关闭的” | 同上 | error |
| receiver_volume_unknown | HA TTS 播“功放当前音量无法读取” | 同上 | error |
| receiver_power_off_failed | HA TTS 播“功放关闭失败” | 同上 | error |
| tivoo_volume_unknown | HA TTS 要求指定绝对音量 | 同上 | error |
| MPD no_match | “没有找到可播放的内容” | Tool 原业务失败/安全语义 | error |
| MPD mutation failed | “播放失败，请稍后再试”或更稳定的现有业务语义 | Tool failure→Qwen 最终失败语音 | error |
| 失败 TTS 自身不可播 | 无可用语音 | 保持失败事实 | error 保留短 TTL |

## 13. 性能与非回归合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| DAVR-C137 | ready 播放路径只增加内存 state read | Denon 已 ready 时不增加网络 service。 | HARD PERFORMANCE |
| DAVR-C138 | 不增加常驻轮询任务 | 本分支不得新增 receiver health polling loop。 | HARD PERFORMANCE |
| DAVR-C139 | MPD Queue/AutoPlay 合同不变 | 不修改既有随机、collection、Queue authority。 | NON-REGRESSION |
| DAVR-C140 | MPD hardware volume 路径不变 | 原 media_player.mpd_server 硬件音量仍可独立使用。 | NON-REGRESSION |
| DAVR-C141 | Tivoo TTS/提示音能力仍可用 | 新 volume/error 逻辑不删除现有音量/提示音/TTS owner。 | NON-REGRESSION |
| DAVR-C142 | local-first/Qwen fallback 不变 | 只新增确定性 volume quick route；其它 transcript 路由顺序保持。 | NON-REGRESSION |
| DAVR-C143 | follow-up 生命周期不变 | error display/语音不得重写既有 follow-up grant/终态。 | NON-REGRESSION |
| DAVR-C144 | Target Speaker Guard 不受影响 | 本分支不改输入 Guard/PCM/STT 生命周期。 | NON-REGRESSION |
| DAVR-C145 | Control Center 事实模型不受破坏 | 新动作只补充真实 service/tool facts，不引入文本猜测。 | NON-REGRESSION |
| DAVR-C146 | feature/tivoo-autonomous-workflows 完全隔离 | 本分支不修改、不依赖该活动分支内容。 | HARD BOUNDARY |

## 14. 后续实现必须通过的合同门禁

| 门禁 | 后续必须证明 |
|---|---|
| AUTHORITY | MPD-Server 仍是音乐权威；Denon 仅管理输出链；没有 MPD-Server 后端修改。 |
| READY-NOOP | on+CBL/SAT+DIRECT 时一次 state read、零 Denon service、一次 MPD mutation。 |
| SOURCE-MODE | source 切换后无条件再设 DIRECT；source 已正确时只补 mode。 |
| POWER-ON | listener-first、turn_on once、event wait、有限 timeout、全路径 listener cleanup、无 polling。 |
| GUARD-COVERAGE | play_song/collection/random/next/previous/media_play 都不能绕过 Guard；pause/seek/AutoPlay 不触发。 |
| PLAYING-RESUME | MPD 已 PLAYING 的显式 media_play 仍先修复 Denon，再允许 MPD no-op。 |
| PREFLIGHT-NO-POWER | collection no_match / random no candidate 不开功放。 |
| VOLUME-AUTO | Denon on→receiver，off→Tivoo，unknown/unavailable→error。 |
| VOLUME-EXPLICIT | receiver off 不自动开机；explicit Tivoo 不读 Denon。 |
| RELATIVE-PERCENT | Denon relative 默认 5%、显式 amount 保留；复用一次 state read 并只调用一次 volume_set；非法 volume_level 安全失败。 |
| TIVOO-CACHE | 所有成功 tivoo.set_volume 在 service 成功边界更新 cache；失败不更新；重启后 unknown 不猜。 |
| LOCAL-ROUTE | matcher 只解析 operation/target/value/optional amount，设备选择进入 Router；local hit 不重复走 Qwen；generic `TivooSetVolume` sentence 不得抢未点名设备表达。 |
| EXPLICIT-STOP | pause 与 stop 分离；stop 固定 pause→一次 state read→最多一次 turn_off，禁止 turn_on/retry/queue clear。 |
| MCP-SURFACE | 两个专用 volume Tools + `tivoo__StopListeningMusic` enabled，三个 raw volume Tools 在 Qwen frontend disabled；底层 HA service 保留。 |
| MCP-ERROR | 不依赖 JSON error passthrough；安全错误文本能经 tool.call failed 供 Qwen 生成最终失败语音。 |
| LOCAL-ERROR-TTS | 本地业务失败复用现有 TTS-only→TTS_PLAY 链路，不只播放 generic failure ACK。 |
| ERROR-DISPLAY | 真实失败触发 error intent；不解析模型回复/MCP result；优先级不被 SPEAKING/TOOLUSE 立即覆盖。 |
| CONTEXT | Denon prepare 与 MPD/volume mutation 保持真实 HA Context/事件关联，Control Center 可审计。 |
| TIMEOUT | X1200W 实测冻结 power-on/MCP timeout；无超长兜底或无限 retry。 |
| CONCURRENCY | prepare 可串行，但用户的两个 mutation 不被合并。 |
| NON-REGRESSION | Queue/AutoPlay、MPD hardware volume、TTS、follow-up、Target Speaker Guard、Control Center 均保持原合同。 |

## 15. 首版明确不做

- 修改 MPD-Server 后端；
- Denon/MPD 6600 私有直连；
- 除 explicit stop 外自动关功放；
- AutoPlay 每曲 receiver check；
- 周期 Denon health polling；
- source/mode 被用户改动后自动抢回；
- Denon 与 MPD/DAC 音量同步；
- 小爱红外 fallback；
- Zone2 / Audyssey / Dynamic EQ / mute 重构；
- Tivoo 新硬件音量读回；
- 独立“功放准备”MCP Tool；
- Qwen 侧 Denon state machine；
- 自定义 MCP JSON error passthrough 合同；
- 新错误音频协议或第二套 TTS player；
- Denon 专用错误动画；
- 自动多次 service retry；
- rollback/复杂跨设备事务；
- 全局 mutation 去重/合并。

## 16. 合同结论

V1 控制关系冻结为：

~~~text
显式音乐 mutation
→ MPD HA shared guarded mutation boundary
→ Denon Playback Guard
→ 必要时 ON + CBL/SAT + DIRECT
→ 原 MPD-Server mutation

普通听音音量
→ Local matcher 或 Qwen semantic Tool
→ Listening Volume Router
→ auto: Denon on ? receiver : Tivoo
→ explicit: 严格指定目标

业务失败
→ HA 内部稳定 code + user_message
→ local: 现有 HA TTS-only → TTS_PLAY
→ Qwen: MCP 边界安全错误文本 → tool.call failed → 最终错误语音
→ Tivoo: 真实失败事件驱动现有 error 动画
~~~

实现阶段若需要打破以下任一条，必须先回到设计/合同层重新审查，而不能静默修改：

1. MPD-Server 的音乐权威与 Queue/AutoPlay 语义；
2. source 切换后必须显式再设 DIRECT；
3. off→on 的 listener-first 事件等待；
4. 正常播放动作一次 Denon state read、无周期检查；
5. 音量设备选择必须经过同一 Router；
6. Qwen 不直接拥有 Denon state machine；
7. 本地与 Qwen 的失败反馈均来自真实业务失败事实；
8. Tivoo error 显示不依赖解析模型回复或 MCP 错误文本。
