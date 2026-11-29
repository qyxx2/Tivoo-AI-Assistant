# MPD-Server Home Assistant 集成合同矩阵

日期：2026-11-29
分支：feature/mpd-server-ha-integration
上位设计：docs/superpowers/specs/2026-11-29-mpd-server-ha-integration-design.md
状态：V1 规范合同；本文只冻结边界与验收语义，不实施代码、不部署、不修改 MPD-Server。

## 1. 适用范围与核对基线

本矩阵用于后续实现 Home Assistant mpd_server 自定义集成、media_player、HA services、LLM Tools、Tivoo 本地快速路径以及 Qwen Assist MCP 调用。

合同依据同时包括：

- 上位设计文档；
- 当前 MPD-Server 真实 API 与 schema；
- 当前 MPD-Server Queue / Playback / AutoPlay / control_target / idempotency 实现；
- 当前 HA Assist MCP / LLM Tool 既有项目合同；
- 当前 Tivoo local-first → Qwen fallback 与 follow-up 合同。

本矩阵不重新设计 MPD-Server，不把未来实现细节冒充已存在接口。

### 1.1 已核对的关键真实接口

| 能力 | 当前真实接口/事实 |
|---|---|
| 全量状态 | GET /api/state |
| 实时通知 | WS /api/realtime；首包为 snapshot，后续主要为 invalidate，不携带新的完整 state |
| 搜索集合 | GET /api/library/search?q=... |
| 搜索分组 | GET /api/library/search/results?q=... |
| 单曲 metadata | GET /api/library/songs/{song_id} |
| 全曲库歌曲 | GET /api/library/songs |
| 普通“立即播放单曲” | POST /api/playback/songs/{song_id}/play；保留既有 pending Queue / playback context |
| 新建 TRACK context | POST /api/playback/tracks/{song_id}/play；清掉旧 pending，建立新的单曲 context，再按现有 AutoPlay refill |
| 集合播放 | POST /api/playback/collections/play |
| Resume | POST /api/playback/resume；必须携带 control_target |
| Seek | POST /api/playback/seek；服务端支持 guarded target |
| 硬件音量 | GET/PUT /api/system/hardware-volume |
| Mutation 幂等 | 除明确豁免的 read-like collection build 外，/api 下 POST/PUT/PATCH/DELETE 均要求 Idempotency-Key |
| AutoPlay | LOW_WATERMARK=5，REFILL_COUNT=5；优先 context 未排入 Queue 的歌曲，再补全曲库随机候选 |

### 1.2 设计文字的一处事实修正

上位设计的“无范围全曲库随机 → 随机挑一首 → MPDPlaySong → AutoPlay”表达的是正确产品语义，但不能直接映射为 POST /api/playback/songs/{song_id}/play。

真实实现中，该 /songs/.../play 路径在已有播放上下文时会保留原 pending Queue 和原 playback context。若用户正在播放“周杰伦全集”后说“随机播放”，使用该路径会先播放随机挑中的歌曲，随后仍继续旧的周杰伦 pending，不能满足“切换为全曲库随机”的语义。

因此本矩阵冻结：

> 无范围全曲库随机：从 AVAILABLE 全曲库随机选 1 首，然后使用现有 POST /api/playback/tracks/{song_id}/play 建立新的 TRACK context。该路径清掉旧 pending，并继续使用 MPD-Server 原有 AutoPlay。不得为此新增 MPD-Server API。

这只是把设计目标映射到现有真实 API，不改变“随机挑一首 + 原有全曲库 AutoPlay”的产品设计。

## 2. 合同状态标记

- HARD BOUNDARY：不得在实现阶段改写。
- DECIDED：V1 已决定的行为。
- REUSED：必须复用既有能力，不复制第二套实现。
- VERIFIED FACT：已由当前真实代码/API 核对。
- V1 SCOPE：首版公开能力范围。
- DEFERRED：真实服务端存在，但本版本不要求公开或实现。

## 3. 权威、职责与禁止边界

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C01 | MPD-Server 唯一音乐业务权威 | Library、Search、Collection、Queue、Playback、History、AutoPlay、hardware volume、recovery、MPD execution 全部仍由 MPD-Server 决定。 | HARD BOUNDARY |
| MSHA-C02 | 禁止直连 MPD 6600 | HA mpd_server、Qwen、Tivoo 均不得创建 MPD protocol client、配置 MPD password 或 fallback 到 6600。 | HARD BOUNDARY |
| MSHA-C03 | HA 不建立第二份 Queue 权威 | HA 只缓存最近一次权威 snapshot，不自行持久化或推演业务 Queue。 | HARD BOUNDARY |
| MSHA-C04 | 不乐观伪造最终状态 | playing/paused/current/queue/volume 的最终值只能来自 MPD-Server response 或后续权威 snapshot。 | HARD BOUNDARY |
| MSHA-C05 | 搜索与 Queue 分离 | search/search_results 只读；搜索、推荐、候选展示不得自动 mutation Queue。 | HARD BOUNDARY |
| MSHA-C06 | 所有真实音乐 mutation 经 MPD-Server public API | HA service、media_player、LLM Tool 和 Tivoo 本地快速路径最终都必须落到同一个 MPDServerClient。 | HARD BOUNDARY |
| MSHA-C07 | V1 不重做 MPD-Server 核心 | 不修改 QueueManager、PlaybackService、AutoPlay、RealtimeCoordinator、MPD adapter，除非后续实现用真实证据证明公开 API 存在必要缺口。 | DECIDED |
| MSHA-C08 | 不增加固定 Queue 小上限 | 不设置 8/10/20 首等人为 cap；用户明确要求的正常歌手/专辑/playlist collection 可以完整创建。 | HARD BOUNDARY |
| MSHA-C09 | 不新增 Queue window/compact realtime | V1 直接使用现有 FullStateSnapshot 与 realtime invalidate 协议。 | DECIDED |
| MSHA-C10 | 完整 Queue 不进入 LLM Tool result | Tool 只返回 current/previous/next/count/remaining 与少量 metadata。 | HARD BOUNDARY |
| MSHA-C11 | 不新建第二个 MCP Server | MPD Tools 通过 HA 原生 LLM Tools → /api/mcp/assist 暴露。 | REUSED |
| MSHA-C12 | mpd_server 是独立 HA 集成 | 放在 homeassistant/custom_components/mpd_server/，不得塞进 tivoo 集成本体。 | DECIDED |
| MSHA-C13 | Tivoo 不播放音乐 PCM | Tivoo 仍只负责语音交互与显示；音乐继续 NAS MPD → USB DAC。 | HARD BOUNDARY |
| MSHA-C14 | AutoPlay 逻辑归 MPD-Server | HA 不开关、不重写、不复制 AutoPlay refill 算法。 | HARD BOUNDARY |
| MSHA-C15 | hardware volume 只经 MPD-Server | HA 不直接访问 ALSA mixer、MPD setvol 或 NAS shell。 | HARD BOUNDARY |

## 4. Config Flow、Client 与状态同步

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C16 | Config Flow 字段最小化 | 仅 host、port、可选 name；不得出现 MPD host、6600、MPD password。 | V1 SCOPE |
| MSHA-C17 | 单一 Client | Entity、services、LLM Tools 共用一个 MPDServerClient 与同一 config entry runtime。 | DECIDED |
| MSHA-C18 | 启动先读权威 state | entry setup 时先 GET /api/state；成功后才能建立可用 entity 状态。 | DECIDED |
| MSHA-C19 | realtime 首包是完整 snapshot | WS /api/realtime 的 type=snapshot 可以替换本地缓存，但不得把后续 invalidate 当成完整状态。 | VERIFIED FACT |
| MSHA-C20 | invalidate 触发 state refresh | 收到更高 sequence 的 invalidate 后，合并并触发 GET /api/state；同一时刻多个 invalidate 可 coalesce 成一次 refresh。 | DECIDED |
| MSHA-C21 | epoch/sequence 防倒退 | 同 epoch 不接受低于当前 sequence 的状态；epoch 改变时用新的完整 snapshot 重建缓存，不拼接旧 epoch。 | DECIDED |
| MSHA-C22 | WS 断线后的恢复 | 低频重连，并重新 GET /api/state；不得每秒轮询顶替 realtime。 | DECIDED |
| MSHA-C23 | 单次 WS 断开不等于 MPD-Server 已死 | 若重新 GET /api/state 仍成功，可继续使用最新权威 state 并尝试重连；只有状态读取/连接事实证明不可达时才标 unavailable。 | DECIDED |
| MSHA-C24 | server 不可达时无 fallback | media_player unavailable；service/Tool 明确失败；禁止改连 MPD。 | HARD BOUNDARY |
| MSHA-C25 | mutation 必带 Idempotency-Key | 所有 MPD-Server mutation 由 client 自动生成并携带 key，调用层不得遗漏。 | VERIFIED FACT / HARD BOUNDARY |
| MSHA-C26 | key 绑定“逻辑操作” | 用户新发起的一次 mutation 必须使用新 key；同一次逻辑 mutation 因传输重试且 method/path/body 完全相同，必须复用原 key。 | HARD BOUNDARY |
| MSHA-C27 | 未知结果不得换 key 盲重试 | 如果请求可能已在服务端执行但 response 丢失，只允许相同 payload + 相同 key 的有限 transport retry；不得换新 key 重做副作用。 | HARD BOUNDARY |
| MSHA-C28 | payload 改变必须换 key | 例如刷新 stale control_target 后重新构造 resume/seek body，属于新的 payload，必须用新 key；旧 key 不得绑定不同 body。 | HARD BOUNDARY |
| MSHA-C29 | mutation 成功后仍以权威状态收敛 | HTTP 成功 response 可以立即更新已确认字段；随后 realtime/state refresh 继续作为最终收敛来源。 | DECIDED |
| MSHA-C30 | 错误码不被吞成 bool | client 保留服务端 HTTP status、error.code、message；上层映射成 HA/Tool 错误，不把 409/404/502/503 都变成 generic false。 | DECIDED |

## 5. media_player.mpd_server 合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C31 | 单一标准实体 | 每个 config entry 首版创建一个 media_player.mpd_server；不为 song/artist/album 创建实体。 | V1 SCOPE |
| MSHA-C32 | 状态映射 | PLAYING→playing；PAUSED→paused；STOPPED→idle；server unreachable→unavailable。 | DECIDED |
| MSHA-C33 | current metadata 来自 snapshot | media_title/artist/album/duration 只取 current_song / playback observation 的真实字段。 | HARD BOUNDARY |
| MSHA-C34 | position 不靠本地猜业务状态 | media_position 取服务端 position_seconds；media_position_updated_at 对应权威观测时间。HA 标准 UI 可按其常规语义显示进度，但 integration 不把本地推算写回成服务端事实。 | DECIDED |
| MSHA-C35 | volume feature 条件暴露 | 仅当 hardware volume 当前能力可用且有合法 percent 时暴露/更新 volume_level；不可用时不得伪造 0。 | DECIDED |
| MSHA-C36 | volume 映射 | HA 0.0..1.0 映射为 MPD-Server 0..100 整数并调用 PUT /api/system/hardware-volume；最终值采用服务端 readback。 | DECIDED |
| MSHA-C37 | media_play 已 playing | 已是 PLAYING 时作为 no-op，不发“随机找一首”等新 mutation。 | DECIDED |
| MSHA-C38 | media_play 从 paused 恢复 | 使用最新合法 playback_observation.control_target 调 POST /api/playback/resume。 | HARD BOUNDARY |
| MSHA-C39 | media_play 无 target 不猜歌 | STOPPED 或 PAUSED 但没有合法可恢复 control_target 时，可刷新一次 state；仍无 target 则明确失败。不得随机播放、播放第一首或整库。 | HARD BOUNDARY |
| MSHA-C40 | pause | 调现有 POST /api/playback/pause；不直接写本地 state。 | REUSED |
| MSHA-C41 | next/previous | 调现有 /api/playback/next 与 /previous；不自行移动 HA 侧 Queue。 | REUSED |
| MSHA-C42 | seek 使用 guarded target | seek 必须使用当前合法 control_target；target 缺失时允许刷新一次，仍缺失则失败，不使用无 target 的兼容路径绕过保护。 | HARD BOUNDARY |
| MSHA-C43 | stale target 最多重新判定一次 | PLAYBACK_TARGET_CONFLICT 后刷新一次 state；只有用户意图仍适用于当前 occurrence 时才允许构造新 target 做一次新逻辑请求。 | DECIDED |
| MSHA-C44 | V1 不额外造标准控制同义服务 | pause/resume/next/previous/seek/volume 只走标准 media_player service。 | HARD BOUNDARY |
| MSHA-C45 | 不要求 generic play_media | V1 不实现“把任意 URL/媒体 ID 交给 media_player.play_media”的通用播放器语义。 | V1 SCOPE |

## 6. HA Services 合同

### 6.1 mpd_server.search

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C46 | 输入 | query 必须是非空白字符串；preview_limit 默认 3，允许 1..5。 | DECIDED |
| MSHA-C47 | canonical 匹配集合 | GET /api/library/search?q=... 的 ordered song_ids 作为本次搜索的真实匹配集合与 preview 顺序来源。 | REUSED |
| MSHA-C48 | group identity 来源 | GET /api/library/search/results?q=... 只用于获取 artist/album/genre/tag/year 等真实 group identity；不得由 HA 根据字符串自己生成 source_id。 | REUSED |
| MSHA-C49 | total 定义 | total = canonical search collection 中去重后的 AVAILABLE song_id 数量；不得用 preview 长度或 search_results 的 direct song_ids 长度冒充 total。 | HARD BOUNDARY |
| MSHA-C50 | preview 定义 | 只取 canonical ordered song_ids 的前 preview_limit 个，再按需读取 metadata；完整匹配列表只留在 HA 内部调用过程，不返回给 Qwen。 | HARD BOUNDARY |
| MSHA-C51 | response 最小字段 | query、total、preview、has_more、可确认 group identity；preview 项至少含 song_id/title/artists/album，禁止返回 lyrics/file_uri/完整 Queue。 | V1 SCOPE |
| MSHA-C52 | group 不返回成员大列表 | 可返回 kind/source_id/name/song_count 等摘要，不把 group.song_ids 全量透传给 LLM。 | HARD BOUNDARY |
| MSHA-C53 | 搜索零副作用 | search 前后 Queue revision/playback 不应因该 service 改变。 | HARD BOUNDARY |

### 6.2 mpd_server.play_song

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C54 | 输入只接受 song_id | 不接受 title/artist 自由文本，也不在该 service 内重新搜索猜 ID。 | HARD BOUNDARY |
| MSHA-C55 | 普通点歌使用保留 Queue 语义 | 调 POST /api/playback/songs/{song_id}/play；这是“立即播放选中的一首，同时保留正常 Queue 上下文”的现有语义。 | VERIFIED FACT / DECIDED |
| MSHA-C56 | 无效/不可用歌曲由服务端裁决 | 404/PLAYBACK_REQUEST_INVALID 等错误向上层传播；HA 不偷偷换成其它同名歌曲。 | HARD BOUNDARY |

### 6.3 mpd_server.play_collection

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C57 | V1 service 受控 source_type | 首版公开 ARTIST、ALBUM、PLAYLIST、FAVORITES、GENRE、TAG、SEARCH。 | V1 SCOPE |
| MSHA-C58 | YEAR/LIBRARY/SONGS 不作为 V1 公共 surface | MPD-Server 当前支持这些 source_type，但上位设计未要求 LLM/HA 首版公开；以后需要时单独扩展合同。 | DEFERRED |
| MSHA-C59 | source_id/query 互斥遵循服务端 | ARTIST/ALBUM/PLAYLIST/GENRE/TAG 必须 source_id；SEARCH 必须 query；FAVORITES 不传 source_id/query。 | REUSED |
| MSHA-C60 | 只公开 randomize | 首版 service 不公开 raw song_ids、random_seed、sort_by、sort_order，避免把底层 collection builder 变成任意 Queue 构造接口。 | HARD BOUNDARY |
| MSHA-C61 | 整体一次调用 | 直接调用 POST /api/playback/collections/play；不得在 HA 拆成 N 次 play_song/queue mutation。 | HARD BOUNDARY |
| MSHA-C62 | 服务端决定成员、去重、availability 和顺序 | HA 不重新实现 CollectionService。 | HARD BOUNDARY |
| MSHA-C63 | 空/无匹配不得口头宣称开始播放 | 如果调用前已有已知 total=0/group song_count=0，直接返回 no_match；任何情况下 Qwen 不得只因 HTTP 200 就声称“已经开始播放”一个实际为空的集合。 | DECIDED |

## 7. LLM Tools / Assist MCP 合同

### 7.1 注册边界

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C64 | 只注册到 Assist API | mpd_server/llm.py 仅在 api_id=assist 返回 Tools；不向管理 API 扩散。 | REUSED |
| MSHA-C65 | 使用 HA LLM Tools 平台 | 继承 HA Tool、使用当前参数 Schema/ToolResult 约定；不自行实现 MCP HTTP。 | REUSED |
| MSHA-C66 | 工具名遵循 integration 前缀 | 设计逻辑名映射为 mpd_server__get_playback_context、mpd_server__search_music、mpd_server__play_song、mpd_server__play_collection、mpd_server__random_library_play。 | DECIDED |
| MSHA-C67 | Tool 与 service/client 同源 | Tool 只做参数校验、调用共享业务函数/client、结果裁剪；不得复制 HTTP/Queue 逻辑。 | HARD BOUNDARY |
| MSHA-C68 | 不增加任意 HA service 调用 Tool | MPD Tools 只覆盖本文明确能力；普通 media_player 控制复用 HA Device Control surface。 | HARD BOUNDARY |
| MSHA-C69 | Tool 结果必须 JSON 且有界 | 不返回 traceback、大型 HTTP body、完整 library、完整 Queue、完整 group song_ids。 | HARD BOUNDARY |

### 7.2 get_playback_context

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C70 | 来源 | 只从最新权威 FullStateSnapshot 生成；必要时最多主动刷新一次 GET /api/state。 | HARD BOUNDARY |
| MSHA-C71 | current | snapshot.current_song + position=0 occurrence；没有 current 时返回 null，不猜最后一首。 | DECIDED |
| MSHA-C72 | previous | Queue 中离 current 最近的已播放 occurrence，即最大 negative position；不存在则 null。 | DECIDED |
| MSHA-C73 | next | Queue 中最小 positive position；不存在则 null。 | DECIDED |
| MSHA-C74 | queue_position | 以当前 Queue occurrence 位置关系计算为 已播放 occurrence 数 + 1；若无 current 则 null。 | DECIDED |
| MSHA-C75 | queue_count | 当前 snapshot.queue.items 总 occurrence 数；不把 library/search count 混进来。 | DECIDED |
| MSHA-C76 | remaining | position>0 的 occurrence 数；不预测未来 AutoPlay 尚未 materialize 的歌曲。 | HARD BOUNDARY |
| MSHA-C77 | metadata 有界 | current/previous/next 只带回答所需 song_id/title/artists/album；不返回完整 Queue。 | HARD BOUNDARY |

### 7.3 search_music

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C78 | 与 mpd_server.search 同语义 | query/preview_limit/total/preview/group identity 必须完全复用同一实现。 | HARD BOUNDARY |
| MSHA-C79 | Tool description 禁止模型把 preview 当 total | total 与 preview 数量必须分别表述。 | DECIDED |
| MSHA-C80 | 不虚构候选 | 模型只能引用 Tool 返回的 song/group；需要其它候选时再次 search。 | HARD BOUNDARY |
| MSHA-C81 | 多结果优先确认意图 | 结果较多时先报告 total，再按“推荐/随机/具体歌曲”等用户意图继续；搜索本身不播放。 | DECIDED |

### 7.4 play_song

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C82 | 只接受真实 song_id | Tool description 明确要求 ID 来自当前/先前 MPD Tool 结果，不允许模型把歌名当 ID。 | HARD BOUNDARY |
| MSHA-C83 | 复用普通 play_song service | 调 /songs/{song_id}/play；适用于搜索后确认、推荐后确认、选择某个候选。 | REUSED |
| MSHA-C84 | 失败不换歌 | 404/unavailable 时报告失败或重新搜索，不自动挑同名另一首。 | HARD BOUNDARY |

### 7.5 play_collection

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C85 | Tool source_type 与 V1 service 一致 | ARTIST、ALBUM、PLAYLIST、FAVORITES、GENRE、TAG、SEARCH；不暴露 LIBRARY/SONGS/YEAR。 | V1 SCOPE |
| MSHA-C86 | identity 必须来自真实 group/已知实体 | 有 source_id 的类型优先使用 search Tool 返回的真实 source_id；不得把“周杰伦”字符串直接当 artist_id。 | HARD BOUNDARY |
| MSHA-C87 | SEARCH 保留 query scope | 只有自然语言范围不能唯一映射稳定 group identity 时才用 SEARCH query；不得把 query 预先展开成 song_ids 传给模型。 | DECIDED |
| MSHA-C88 | randomize 只改变 collection 顺序 | randomize=true 不改变 AutoPlay 模式，也不改成全曲库随机 Tool。 | HARD BOUNDARY |

### 7.6 random_library_play

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C89 | 只表示“无范围全曲库随机” | 不能用于“随机播放周杰伦/这张专辑/这个 playlist”。 | HARD BOUNDARY |
| MSHA-C90 | 候选来源 | HA 内部 GET /api/library/songs，过滤 availability_status=AVAILABLE；完整列表不进入 Tool result。 | DECIDED |
| MSHA-C91 | 无可用歌曲明确失败 | AVAILABLE 候选为空时不发送播放 mutation。 | DECIDED |
| MSHA-C92 | 随机只选一个起点 | HA 随机选 1 个 song_id，不对整个 library 生成随机 Queue。 | HARD BOUNDARY |
| MSHA-C93 | 必须开启新 TRACK context | 使用 POST /api/playback/tracks/{song_id}/play，而不是普通 /songs/{song_id}/play；旧 pending 必须被清掉。 | VERIFIED FACT / HARD BOUNDARY |
| MSHA-C94 | 后续完全交给现有 AutoPlay | TRACK context 建立后由 MPD-Server 现有 AutoPlay 按既有 LOW_WATERMARK/REFILL_COUNT 和全库候选策略补歌；HA 不自行追加随机歌曲。 | HARD BOUNDARY |

## 8. Collection、随机与 AutoPlay 语义矩阵

| 用户意图 | 必须调用 | Queue 语义 | AutoPlay |
|---|---|---|---|
| 搜索“周杰伦” | search_music | Queue 不变 | 不变 |
| 播放搜索结果第二首 | play_song(song_id) | 立即播放该 song occurrence；正常保留现有 pending | 保持现有 |
| 随机播放 | random_library_play | 选 1 首；新 TRACK context；旧 pending 清除 | 原有全曲库 AutoPlay |
| 随机播放周杰伦 | play_collection(ARTIST, source_id, randomize=true) | 完整 artist collection 随机排序后整体成为 MANUAL Queue | 不修改；collection 之后按原逻辑补全库 |
| 随机播放这张专辑 | play_collection(ALBUM, source_id, randomize=true) | 完整 album collection 随机排序后整体成为 MANUAL Queue | 不修改 |
| 播放周杰伦全部歌曲 | play_collection(ARTIST, source_id, randomize=false) | 完整 artist collection | 不修改 |
| 播放 playlist | play_collection(PLAYLIST, source_id, randomize=false) | 完整 playlist collection | 不修改 |
| 随机播放 playlist | play_collection(PLAYLIST, source_id, randomize=true) | 完整 playlist 随机排序 | 不修改 |
| 推荐几首 | search/read only | Queue 不变，除非用户随后确认播放 | 不变 |

补充合同：

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C95 | scoped random 必须保留 scope | ARTIST/ALBUM/PLAYLIST/GENRE/TAG/SEARCH 的 randomize 只打乱该 collection。 | HARD BOUNDARY |
| MSHA-C96 | 完整 collection 可以正常 materialize | 20～50 首等普通规模不截短、不分页成伪 Queue、不改造成“只播一首”。 | HARD BOUNDARY |
| MSHA-C97 | AutoPlay 低水位提前补歌不改变播放优先级 | 小 collection 可能在尚未播完时就已追加 AUTOPLAY occurrence，但所有 collection MANUAL pending 仍排在这些 AutoPlay 项之前；不得把“已 refill”误解成“提前跳出 collection”。 | VERIFIED FACT |
| MSHA-C98 | 不把 AutoPlay 当 scoped-random 实现 | 不能用“随机挑一首周杰伦 + 全库 AutoPlay”冒充随机播放周杰伦。 | HARD BOUNDARY |
| MSHA-C99 | 不为低概率超大集合预造复杂限制 | 若未来几百/几千首 collection 实测成为问题，再单独设计确认/优化；V1 不增加隐式截断。 | DECIDED |

## 9. Tivoo 本地快速路径与 Qwen 多轮

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C100 | 本地快速路径只覆盖确定命令 | 下一首、上一首、暂停、继续播放直接调用 media_player.mpd_server。 | V1 SCOPE |
| MSHA-C101 | 本地命中不创建 Qwen turn | 延续现有 local-first 合同；不得本地执行后再让 Qwen/MCP 重复执行。 | REUSED |
| MSHA-C102 | 搜索/随机/条件控制走 Qwen | 需要语义范围、候选确认或状态条件判断的命令不硬塞固定 intent。 | DECIDED |
| MSHA-C103 | 多轮范围依赖现有 Qwen conversation | 搜索结果中的 song_id/source_id 可由活动 Qwen 上下文继续引用；不新增 pending-search DB。 | REUSED |
| MSHA-C104 | 上下文丢失则重新搜索 | 不从 HA 持久化库猜“刚才第二首”或旧 source_id。 | HARD BOUNDARY |
| MSHA-C105 | follow-up 继续沿用现有门控 | assistant final 问句、TTS 实际完成、续聊窗口等现有语义不因音乐功能改变。 | REUSED |
| MSHA-C106 | 条件控制每步重新读权威状态 | “下一首如果还是这个歌手就再跳一个”必须 read context → mutation → 再 read context → 必要时第二次 mutation。 | HARD BOUNDARY |
| MSHA-C107 | 不允许无界 tool loop | 遵守现有 Qwen MCP 配置的 per-turn/tool call 上限；MPD 集成不得绕过限制自行循环到条件满足。 | HARD BOUNDARY |

## 10. 错误、冲突与重试

| ID | 情况 | 合同 |
|---|---|---|
| MSHA-C108 | MPD-Server unreachable | entity unavailable；service/Tool 返回明确 unavailable；无 MPD 6600 fallback。 |
| MSHA-C109 | STATE_SNAPSHOT_UNAVAILABLE | 不使用旧缓存冒充 fresh；可保留最后状态用于诊断，但 entity 可用性按刷新失败事实处理。 |
| MSHA-C110 | PLAYBACK_TARGET_CONFLICT | 刷新 state 一次；重新判断用户意图与当前 occurrence；符合时使用新 target + 新 idempotency key 最多再尝试一次。 |
| MSHA-C111 | QUEUE_REVISION_CONFLICT | 不由 HA 猜 revision 或无限重试；刷新权威 state 后把失败交给上层重新决定。 |
| MSHA-C112 | IDEMPOTENCY_KEY_CONFLICT | 视为 client 逻辑错误；不得自动生成新 key 隐藏 payload/key 复用错误。 |
| MSHA-C113 | PLAYER_UNAVAILABLE / hardware unavailable | 明确失败，不修改本地 state 假装成功。 |
| MSHA-C114 | PLAYER_COMMAND_FAILED / reconciliation failed | 明确失败；等待后续权威 state/recovery，不重复发送新副作用。 |
| MSHA-C115 | 搜索 total=0 | 返回空 preview/has_more=false；Qwen说明没找到，不播放。 |
| MSHA-C116 | artist/album group 歧义 | 先要求用户确认 group；不得选择“看起来最像”的 source_id。 |
| MSHA-C117 | song_id 404/unavailable | 不按 title 自动 fallback 到另一 song_id。 |
| MSHA-C118 | 传输 response 丢失 | 相同 method/path/body 才能用同一个 key 做有限 retry；结果不确定时不得换 key 重新执行。 |

## 11. 性能与非回归合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| MSHA-C119 | 不高频轮询 /api/state | realtime invalidate 驱动 refresh；断线只低频重连。 | HARD PERFORMANCE |
| MSHA-C120 | LLM payload 有界 | search preview ≤5；playback context 只 current/prev/next/count；完整 library/Queue 不进 MCP。 | HARD PERFORMANCE |
| MSHA-C121 | 全库随机内部读取可接受 | V1 允许 random_library_play 内部 GET /api/library/songs；若未来成为真实瓶颈，再增加最小 server 随机接口。 | DECIDED |
| MSHA-C122 | 不为了性能删 execution identity/recovery | control_target、idempotency、reconciliation、confirmed observation 全部保留。 | HARD BOUNDARY |
| MSHA-C123 | 正常 collection 不被性能优化截断 | 明确 scoped collection 的完整性优先于未证实的规模担忧。 | HARD BOUNDARY |
| MSHA-C124 | 不影响 Guard/STT/TTS/display 主链 | mpd_server 集成失败不能改变 Target Speaker Guard、Sherpa、Qwen audio、follow-up、表情状态机的既有生命周期。 | HARD BOUNDARY |
| MSHA-C125 | 不增加设备协议音乐流量 | S3/Classic/Tivoo 不新增 MPD/音乐 PCM/Queue 同步协议。 | HARD BOUNDARY |

## 12. 后续实现必须通过的合同门禁

| 门禁 | 后续必须证明 |
|---|---|
| AUTHORITY | HA/Qwen/Tivoo 无 MPD 6600 client；所有真实 mutation 均经过 MPD-Server public API。 |
| STATE | startup GET state、WS snapshot、invalidate→refresh、epoch/sequence、防倒退、断线恢复正确。 |
| IDEMPOTENCY | 每个新逻辑 mutation 新 key；同 payload transport retry 复用 key；未知结果不换 key 重做。 |
| CONTROL-TARGET | resume/seek 使用真实 control_target；stale target 只刷新一次并重新判断。 |
| MEDIA-PLAYER | state/current/position/volume 与权威 snapshot/readback 一致；STOPPED 无 target 的 play 不猜歌。 |
| SEARCH | total 与 preview 不混淆；group identity 真实；search 零 Queue mutation；Tool result 有界。 |
| PLAY-SONG | 普通候选点歌使用 /songs/{id}/play 并保留现有普通 Queue 语义。 |
| RANDOM-LIBRARY | 在预先存在 artist/album pending Queue 的情况下，“随机播放”必须清掉旧 pending、建立新 TRACK context，并由现有全库 AutoPlay 接管。 |
| SCOPED-RANDOM | ARTIST/ALBUM/PLAYLIST 等 randomize 创建完整限定 collection，不能退化成 random-library。 |
| AUTOPLAY | scoped collection 与 full-library random 均未修改现有 AutoPlay 开关、阈值和 refill 算法。 |
| MULTI-TURN | 搜索→确认、搜索歌手→“随机吧”、条件 next 等流程保留真实 song_id/source_id，并在 mutation 后重新读取权威状态。 |
| ERROR | unreachable、409、404、502、503 不被伪装成功；无 fallback；无无限 retry。 |
| NON-REGRESSION | Guard、local-first、Qwen fallback、TTS、follow-up、显示状态机不被音乐集成改写。 |

## 13. 首版明确不做

- MPD 6600 直连或 fallback；
- 通用 MPD proxy；
- 通用 play_media URL 播放器；
- 完整 Queue / library / lyrics 暴露给 LLM；
- 为 song/artist/album 建 HA entity；
- arbitrary song_ids Queue builder；
- LIBRARY/SONGS/YEAR collection 的公共 HA/LLM surface；
- fixed Queue cap；
- Queue window / compact realtime；
- pending-search DB；
- 第二个 MCP Server；
- 自定义 AutoPlay；
- Tivoo 音乐 PCM 输出；
- 为极大 collection 预先设计复杂确认/分页/分段灌 Queue。

## 14. 合同结论

V1 的控制关系冻结为：

HA media_player / services / LLM Tools / Tivoo local route
→ 单一 MPDServerClient
→ MPD-Server public HTTP / realtime API
→ MPD-Server Queue / Playback / AutoPlay / recovery
→ MPD
→ USB DAC

其中三类最容易混淆的播放语义必须始终分开：

1. 普通搜索点歌：确认一个 song_id → /songs/{id}/play，正常保留现有 Queue。
2. 无范围全曲库随机：随机挑 1 个 AVAILABLE song_id → /tracks/{id}/play，开启新 TRACK context → 原有全曲库 AutoPlay。
3. 明确范围随机/全部播放：/collections/play，完整 materialize 用户指定 collection；randomize 只改变该 collection 顺序；AutoPlay 原样保留。

任何后续实现若需要打破以上三条中的任一条，必须先回到设计/合同层重新审查，不能在实现阶段静默改变语义。
