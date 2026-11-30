# MPD-Server Home Assistant 集成与 Tivoo 对话式音乐控制设计

日期：2026-11-29  
基线：`main@f78fd12`  
功能分支：`feature/mpd-server-ha-integration`

> 本文只定义设计边界、总体架构、MPD-Server/HA/Qwen/Tivoo 的职责、队列性能约束和首版能力范围。
> 本文不直接实施代码、不创建合同矩阵、不修改 MPD-Server 或 NAS 运行配置。
>
> 两条不可退让的上位约束：
>
> 1. **MPD-Server 继续是唯一业务控制权威。** HA、Qwen、Tivoo 不得直接连接 MPD 6600，不得绕过 MPD-Server 操作 MPD queue/output/playback。
> 2. **避免无必要地一次性创建超长 Queue。** 不给正常使用设置人为固定的小上限；HA/Qwen 只需按用户真实意图调用 MPD-Server。普通点歌播放单曲，全曲库随机播放采用“随机挑一首 + 现有全曲库 AutoPlay”；用户明确要求随机播放某个歌手、专辑或其它限定集合时，则保留该范围并使用 MPD-Server 的 collection/randomize 语义。

## 1. 目标

在 Home Assistant 中新增独立的 `mpd_server` 自定义集成，把现有 MPD-Server 的局域网 API 映射成：

- 一个标准 `media_player.mpd_server`；
- 少量适合 Script / Automation 的结构化 services；
- 少量适合 HA Assist MCP / Qwen 的结构化 LLM Tools；
- 对现有 MPD-Server 权威状态、Queue 和搜索能力的轻量适配。

Tivoo 不直接接 MPD-Server API。Tivoo 继续只负责唤醒、采音、STT、语音反馈、续聊和显示；音乐本体仍由 NAS 上 MPD → USB DAC 输出。

目标交互包括：

- “上一首 / 下一首 / 暂停 / 继续播放”；
- “现在播放的是哪首歌”；
- “下一首是什么 / 上一首是什么”；
- “列表还剩几首 / 我现在听到第几首”；
- “搜索周杰伦的歌”；
- 搜索结果少时逐项确认；
- 搜索结果多时返回总数并引导“推荐几首 / 随机播放”；
- “下一首如果还是这个歌手就再跳一个”等多步自然语言控制；
- HA Script、Automation、Dashboard 与 Qwen 共用同一能力面。

## 2. 非目标

首版不做：

- Tivoo 本体音乐播放；
- MPD HTTPD/PCM 音频流；
- PCM5102 音乐输出；
- Tivoo 直连 MPD-Server；
- HA/Qwen 直连 MPD 6600；
- 通用 MPD 协议代理；
- 将整个音乐库、整个搜索结果或整个 Queue 暴露给 LLM；
- 为每首歌/专辑/歌手创建 HA entity；
- 在 Tivoo 集成内部复制一套 MPD client；
- 用 LLM 自己猜 queue/current/next；
- 把“随机播放”一律误解成“把全曲库随机排序并一次性灌入 Queue”；
- 为了预防尚未出现的普通规模性能问题，额外重做 MPD-Server Queue/realtime 协议。

## 3. 已确认的真实基线

### 3.1 MPD-Server 已有能力

当前 MPD-Server 已提供：

- `GET /api/playback/state`
- `GET /api/playback/queue`
- `POST /api/playback/pause`
- `POST /api/playback/resume`
- `POST /api/playback/next`
- `POST /api/playback/previous`
- `POST /api/playback/seek`
- `POST /api/playback/songs/{song_id}/play`
- `POST /api/playback/songs/{song_id}/play-next`
- `POST /api/playback/songs/{song_id}/queue`
- `GET /api/library/search`
- `GET /api/library/search/results`
- `GET /api/library/songs/{song_id}`
- `GET /api/state`
- `WS /api/realtime`
- hardware volume 状态与控制。

MPD-Server 已经管理：

- Queue occurrence identity；
- queue revision；
- playback context；
- control_target；
- History；
- AutoPlay；
- MPD execution binding；
- recovery / reconciliation；
- idempotency；
- MPD 与业务 Queue 的同步。

这些全部继续属于 MPD-Server。

### 3.2 现有 state/realtime 首版可以直接复用

`GET /api/state` 和 `WS /api/realtime` 已经提供 current song、playback、queue、observation、hardware volume 等 HA 所需状态。

虽然完整 snapshot 会带 `queue.items`，但当前目标不是人为制造几百首长 Queue；日常单曲点播、AutoPlay 和几十首以内的歌手/专辑集合不需要为了这一点重新设计协议。

因此 V1 直接复用现有 state/realtime。若以后真实 HA 使用证明 snapshot 本身成为明显瓶颈，再基于实测单独优化，不在首版预先增加 context-window 或 compact realtime。

### 3.3 Queue 性能风险需要约束“错误调用方式”，不是固定小上限

历史实机记录已经证明数百项 Queue 会明显放大完整 sample、同步和恢复成本，400 项旧路径甚至出现过严重延迟。

因此需要避免的是：

```text
用户只说“随机播放”
→ 把整个全曲库随机排列
→ 一次性 materialize 数百首到 Queue
```

而不是禁止正常的 20～50 首歌手/专辑集合播放。

日常搜索点歌通常只播放用户最终确认的一首，也不会形成长 Queue。

### 3.4 AutoPlay 的真实语义

当前 AutoPlay：

```text
LOW_WATERMARK = 5
REFILL_COUNT = 5
```

并且它是**全曲库随机续播**。

因此随机播放必须按用户指定的范围区分：

- “随机播放”/“全曲库随机播放”：从全曲库随机挑一首作为起点，然后沿用现有 AutoPlay；
- “随机播放周杰伦”：保持“周杰伦”范围，使用歌手/搜索 collection 的 randomize 语义，不能退化成全曲库 AutoPlay；
- “随机播放这张专辑”：保持专辑范围并随机化该 collection；
- 用户明确要求“播放某歌手全部歌曲”：允许正常 collection play，几十首规模不人为限制。

AutoPlay 不应被用来代替带范围的随机播放，因为那会在下一首时丢失用户指定的歌手/专辑范围。

## 4. 总体架构

```text
                        ┌─────────────────────┐
                        │      Qwen / LLM     │
                        └─────────┬───────────┘
                                  │ HA Assist MCP
                                  v
┌──────────┐             ┌─────────────────────┐
│  Tivoo   │--语音/STT-->│   Home Assistant    │
└──────────┘             │                     │
                         │ custom_components/  │
HA Script/Automation --->│ mpd_server          │
Dashboard -------------->│                     │
                         └─────────┬───────────┘
                                   │ HTTP / WebSocket
                                   v
                         ┌─────────────────────┐
                         │     MPD-Server      │
                         │  唯一业务控制权威    │
                         └─────────┬───────────┘
                                   │ MPD protocol
                                   v
                         ┌─────────────────────┐
                         │        MPD          │
                         └─────────┬───────────┘
                                   │
                                   v
                               USB DAC
```

禁止出现：

```text
HA ------> MPD:6600
Qwen ----> MPD:6600
Tivoo ---> MPD:6600
```

## 5. 权威边界

### 5.1 MPD-Server 是唯一控制入口

所有写操作只能是：

```text
HA mpd_server integration
        ↓
MPD-Server public API
        ↓
PlaybackService / QueueManager / OutputManager
        ↓
MPD
```

HA 不维护第二份 Queue 权威，不根据本地 entity state 自行推演 MPD 最终状态。

### 5.2 不绕过 control_target / revision / recovery

Resume、Seek、Queue mutation 等仍使用 MPD-Server 已定义的：

- control_target；
- queue revision；
- request id / Idempotency-Key；
- confirmed observation；
- recovery/reconciliation。

HA 只传递 MPD-Server 要求的结构化参数，并消费服务端确认后的结果。

### 5.3 不乐观伪造状态

HA 可以为了 UI 及时性标记“command pending”，但：

- `media_player` 的最终 playing/paused/current；
- next/previous；
- queue count；
- search result；
- volume；

都必须来自 MPD-Server 返回或其后续权威 observation。

## 6. Home Assistant 状态同步

### 6.1 首版直接复用现有 state/realtime

首版使用 MPD-Server 已有：

~~~text
GET /api/state
WS  /api/realtime
~~~

启动时先读取一次 state，再建立 realtime；WebSocket 断开后低频重连并重新读取 state，不做每秒轮询。

不新增 context-summary、queue-window 或 compact realtime。现有接口已经包含 playback、current_song、queue、playback_observation 和 hardware volume；正常单曲点播、AutoPlay 和几十首的歌手/专辑集合不需要为此维护第二套状态协议。

如果后续真实 HA 使用证明 FullStateSnapshot 本身成为明显瓶颈，再基于实测单独优化。

### 6.2 播放上下文由 HA 做摘要

HA 内部保留最近一次权威 snapshot。给 Qwen 回答“现在是什么歌 / 下一首是什么 / 还剩几首”时，只整理必要字段：

- current；
- previous；
- next；
- queue position / count / remaining；
- 必要的歌手和专辑 metadata。

完整 Queue 不直接作为 LLM Tool result 返回。

## 7. 搜索结果与 Queue 分离

搜索本身只读，不应自动改变 Queue。

HA 可以使用现有 library search/results 得到真实匹配集合，同时只把少量候选 metadata 返回给 Qwen：

~~~text
query = 周杰伦
total = 50
preview = 3
~~~

preview 只是为了减少 LLM token 和语音冗余，不是 Queue 上限。

普通搜索点歌流程：

~~~text
搜索
→ 返回 total + 少量候选
→ 用户确认某一首
→ POST /api/playback/songs/{song_id}/play
~~~

因此日常搜索点歌通常只产生一次单曲播放，不会形成大 Queue。

## 8. 随机播放语义

随机播放必须根据用户有没有指定范围来决定。

### 8.1 无范围 / 全曲库随机

用户说“随机播放”“随机放一首”时，默认是全曲库随机。

正确行为：

~~~text
从现有 library songs 中随机挑 1 首
→ 单曲 play
→ 继续使用 MPD-Server 现有 AutoPlay
~~~

当前 AutoPlay 是全曲库随机续播，因此这正好符合无范围随机的语义。

这里不要使用 LIBRARY collection randomize 把整个曲库一次性随机 materialize 到 Queue。

首版可由 HA 内部读取现有 /api/library/songs 后随机挑一个 AVAILABLE song_id；完整歌曲列表不返回给 Qwen。如果未来曲库大到这一步成为真实成本，再考虑增加“随机取一首”的最小服务端接口。

### 8.2 歌手范围随机

用户说“随机播放周杰伦”时，必须创建并播放完整的“周杰伦”合集 Queue，而不是只随机挑一首。

直接使用 MPD-Server 已有 collection play：

~~~text
source_type = ARTIST
source_id   = 对应 artist_id
randomize   = true
~~~

当前真实实现语义是：

~~~text
CollectionService
→ 解析全部该歌手歌曲
→ randomize=true 只负责打乱 collection.ordered_song_ids
→ PlaybackService.play_context()
→ QueueRepository.replace_with_context()
→ 清掉旧 pending
→ 把整个随机后的合集逐首写成新的 MANUAL Queue
→ 第 1 首 position=0，其余作为 pending
~~~

如果自然语言只得到一个搜索范围而无法唯一映射 artist identity，可以在确认范围后使用 SEARCH collection randomize。

这里**不修改、不禁用、不替换 AutoPlay**。完整合集创建后继续使用 MPD-Server 现有 AutoPlay 逻辑。合集还有足够 pending 时 AutoPlay 不动作；合集接近末尾、pending 低于现有阈值后，AutoPlay 才按原本的全曲库随机规则继续补歌，从而保证指定合集播完后音乐仍然持续播放。

几十首规模的歌手集合允许按当前 collection 语义正常建立 Queue，不加人为的小上限。

### 8.3 专辑和其它明确集合随机

“随机播放这张专辑”：

~~~text
source_type = ALBUM
source_id   = album_id
randomize   = true
~~~

同样是：

~~~text
整个专辑集合
→ 随机打乱顺序
→ 整体创建为 MANUAL Queue
→ 正常播放
→ 接近队尾后继续由现有 AutoPlay 补歌
~~~

同理适用于 playlist、favorites、genre、tag 和明确 search collection。

原则：

> 用户指定了范围，就把这个范围对应的完整 collection 创建为 Queue；randomize 只改变该 collection 的顺序，不改变 AutoPlay。只有无范围的全曲库随机才使用“随机挑一首 + 现有全曲库 AutoPlay”。

## 9. “全部播放”语义

用户明确说“播放周杰伦全部歌曲”“把这张专辑全放一遍”，应尊重用户意图并使用现有 collection play。

例如歌手有 50 首歌，就正常把这 50 首形成该 collection 的 Queue；如果要求随机则先随机排序再建 Queue。不要因为性能优化强行截短，也不要为了这个功能改变 AutoPlay 的现有 refill 逻辑。

真正需要避免的是：

~~~text
用户只是普通搜索点歌
→ 客户端未经确认就把整个搜索结果塞入 Queue

或

用户说无范围“随机播放”
→ 客户端把整个全曲库随机排序并塞入 Queue
~~~

这不包括“随机播放周杰伦/这张专辑”这类明确集合随机；后者本来就应该把对应完整 collection 建成 Queue。

如果未来出现几百或几千首的极大集合并真实造成问题，再针对那个入口增加确认或策略；V1 不为低概率场景提前增加复杂机制。

## 10. MPD-Server 首版改动原则

首版原则上不要求为了 HA 集成修改 MPD-Server 的 Queue、AutoPlay、RealtimeCoordinator 或 MPD adapter。

优先复用：

- /api/state；
- /api/realtime；
- /api/library/search；
- /api/library/search/results；
- /api/library/songs；
- /api/library/songs/{song_id}；
- /api/playback/songs/{song_id}/play；
- /api/playback/collections/play；
- 现有 pause/resume/next/previous/seek/hardware-volume。

只有实现时确认某个必要能力现有公开 API 无法安全表达，才在 MPD-Server 仓库补最小接口。

## 11. Home Assistant 集成

新增独立集成：

~~~text
homeassistant/custom_components/mpd_server/
~~~

不要放入 Tivoo 集成本体。MPD-Server 是独立家庭能力，Tivoo 只是调用者之一；Dashboard、Script、Automation 和其它 Assist Satellite 都应能复用。

### 11.1 配置

Config Flow 首版只需要：

- host；
- port；
- 可选 name。

不得配置 MPD host、6600、MPD password 或任何直连 MPD fallback。

MPD-Server 不可达时，实体标记 unavailable；不能改连 MPD。

### 11.2 Client

单一 MPDServerClient 负责：

- GET /api/state；
- WS /api/realtime；
- pause / resume / next / previous / seek；
- hardware volume；
- library search / search results；
- song metadata；
- play song；
- collection play。

Entity、HA service 和 LLM Tool 共用同一个 client。

## 12. media_player.mpd_server

首版创建标准 media player。

状态映射：

- PLAYING → playing；
- PAUSED → paused；
- STOPPED → idle；
- server unreachable → unavailable。

属性：

- media_title；
- media_artist；
- media_album_name；
- media_duration；
- media_position；
- media_position_updated_at；
- volume_level（hardware volume 可用时）。

标准控制：

- play；
- pause；
- next；
- previous；
- seek；
- volume set。

### 12.1 Play / Resume

media_play 不表示“随便找一首”。

如果当前 PAUSED：

- 使用最新 snapshot 中的合法 control_target；
- 调 MPD-Server resume。

如果当前 STOPPED 且没有合法可恢复目标：

- 不猜测歌曲；
- 不自动播放整个库；
- 返回明确失败。

## 13. HA Services

首版只补标准 media_player 无法表达的能力。

### 13.1 mpd_server.search

输入：

~~~yaml
query: 周杰伦
preview_limit: 3
~~~

内部使用现有 MPD-Server search API，得到真实搜索集合；返回给调用方的 response data 只保留：

- query；
- total；
- 少量 preview metadata；
- has_more；
- 可识别到的 artist / album group identity。

preview_limit 默认 3，可允许到 5。它只限制返回给脚本/Qwen的数据量，不限制搜索本身，也不是 Queue 上限。

### 13.2 mpd_server.play_song

输入 song_id，调用现有：

~~~text
POST /api/playback/songs/{song_id}/play
~~~

搜索点歌默认使用该入口。

### 13.3 mpd_server.play_collection

用于用户明确要求一个集合整体播放或限定范围随机播放，例如：

- 播放周杰伦全部歌曲；
- 随机播放周杰伦；
- 随机播放这张专辑；
- 播放某个播放列表。

底层复用：

~~~text
POST /api/playback/collections/play
~~~

并使用 MPD-Server 原生 source_type / source_id / query / randomize。

HA 不自己重建集合顺序，也不把 collection 拆成大量单曲 mutation。

### 13.4 普通播放控制

上一首、下一首、暂停、继续、seek、volume 使用标准 media_player service，不重复造同义 MPD 专用 service。

## 14. Qwen / HA Assist MCP 工具

复杂口语不限制在固定 HA intent。

MPD 集成注册少量结构化 LLM Tools，并通过现有：

~~~text
/api/mcp/assist
~~~

供 Qwen Frontend MCP Client 调用。

不新建第二个 MCP Server。

### 14.1 MPDGetPlaybackContext

从 HA 保存的最新 MPD-Server snapshot 生成摘要；必要时刷新一次 /api/state。

返回：

- state；
- current；
- previous；
- next；
- queue_position；
- queue_count；
- remaining；
- 必要的 song/artist/album metadata。

覆盖：

- “现在播放什么？”
- “下一首是什么？”
- “上一首是什么？”
- “后面还有几首？”
- “当前第几首？”
- “下一首是不是这个歌手？”

不把完整 Queue 作为 Tool result 返回。

### 14.2 MPDSearchMusic

输入 query 和 preview_limit。

返回：

- total；
- 少量 song preview；
- has_more；
- 现有 search groups 中可确认的 artist / album 等 group identity。

例如搜索“周杰伦”得到 artist group 时，应把对应 source_id 一并保留，供后续限定范围的 collection play 使用。

Tool description 要求模型：

- 不把 preview 数量说成 total；
- 不虚构未返回的歌曲；
- 搜索结果较多时先总结数量，再根据用户意图继续；
- 需要确认时以问句结束，复用现有 follow-up。

### 14.3 MPDPlaySong

只接受真实 song_id。

适合：

- 搜索后二次确认；
- “播放刚才第二首”；
- 推荐后确认某一首。

### 14.4 MPDPlayCollection

调用现有 MPD-Server collection play。

接受受控集合来源：

- ARTIST；
- ALBUM；
- PLAYLIST；
- FAVORITES；
- GENRE；
- TAG；
- SEARCH。

以及 randomize=true/false。

优先传有语义的 source_id；不要让 Qwen 直接拼接大 song_ids 列表。

### 14.5 MPDRandomLibraryPlay

专门表示“无范围的全曲库随机播放”。

实现：

~~~text
GET /api/library/songs
→ HA 内部随机挑 1 个 AVAILABLE song_id
→ MPDPlaySong
→ 后续交给 MPD-Server 现有全曲库 AutoPlay
~~~

完整 library songs 不返回给 Qwen。

它不能用于“随机播放周杰伦”或“随机播放这张专辑”。

## 15. Tivoo 路由策略

### 15.1 本地快速路径

毫无歧义的高频命令：

- 下一首；
- 上一首；
- 暂停；
- 继续播放。

直接调用 media_player.mpd_server，无需 Qwen。

### 15.2 Qwen 对话路径

适合：

- 下一首是什么；
- 后面还剩几首；
- 搜一下周杰伦；
- 随机播放；
- 随机播放周杰伦；
- 随机播放这张专辑；
- 推荐几首；
- 下一首如果还是这个歌手就再跳一个；
- 播放搜索结果里的现场版。

流程：

~~~text
Sherpa STT
  ↓
本地固定能力未命中
  ↓
Qwen
  ↓
HA Assist MCP
  ↓
MPD LLM Tool
  ↓
MPD-Server
~~~

Qwen 负责理解语义，MPD-Server 负责真实音乐控制。

## 16. 多轮搜索与确认

复用现有 Qwen follow-up：

- 同一活动 WebSocket 保持上下文；
- assistant final 问句触发 follow-up；
- TTS 实际播放完成后打开续聊窗口。

例如：

~~~text
Q：搜索周杰伦的歌
A：搜到周杰伦 50 首歌。你想让我推荐几首，还是随机播放？
Q：随机吧
~~~

第二轮必须保留“周杰伦”这个范围，调用：

~~~text
MPDPlayCollection(
  source_type=ARTIST,
  source_id=周杰伦对应ID,
  randomize=true
)
~~~

不能误调用全曲库随机 Tool。

不新增 search session DB、pending-search DB 或第二套 conversation state machine。

如果上下文丢失，重新搜索确认，不猜旧 source_id/song_id。

## 17. 典型对话

### 17.1 当前歌曲

~~~text
Q：现在播放什么？
Tool：MPDGetPlaybackContext
A：现在播放的是周杰伦的《晴天》。
~~~

### 17.2 下一首

~~~text
Q：下一首是什么？
Tool：MPDGetPlaybackContext
A：下一首是周杰伦的《七里香》。
~~~

### 17.3 剩余数量

~~~text
Q：后面还剩几首？
Tool：MPDGetPlaybackContext
A：后面还剩 7 首。
~~~

### 17.4 少量搜索结果

~~~text
Q：搜索晴天
Tool：MPDSearchMusic
→ total=2

A：找到《晴天》和《晴天 Live》。你要哪一个？

Q：现场版
Tool：MPDPlaySong(live_song_id)
A：好，正在播放《晴天 Live》。
~~~

### 17.5 歌手范围随机

~~~text
Q：搜索周杰伦的歌
Tool：MPDSearchMusic
→ artist group 周杰伦
→ total=50

A：搜到周杰伦 50 首歌。你希望我推荐几首，还是随机播放？

Q：随机吧
Tool：MPDPlayCollection(ARTIST, randomize=true)
A：好，开始随机播放周杰伦的歌曲。
~~~

### 17.6 全曲库随机

~~~text
Q：随机播放
Tool：MPDRandomLibraryPlay
→ 随机挑 1 首
→ 单曲 play
→ AutoPlay
A：好，随机播放。
~~~

### 17.7 条件控制

~~~text
Q：下一首如果还是周杰伦就再跳一首

MPDGetPlaybackContext
→ next.artist = 周杰伦

media_player.next

MPDGetPlaybackContext
→ 再读一次真实状态

必要时再次 next
~~~

每一步重新使用 MPD-Server 权威状态，不让模型维护自己的 Queue 镜像。

## 18. 搜索结果、候选与 Queue

核心：

~~~text
搜索结果 ≠ Queue
推荐候选 ≠ Queue
LLM preview ≠ Queue
~~~

典型行为：

~~~text
搜索周杰伦 50 首
→ Queue 不变

推荐几首
→ Queue 不变

确认播放第二首
→ 单曲 play

无范围“随机播放”
→ 随机挑 1 首 + AutoPlay

“随机播放周杰伦”
→ ARTIST collection randomize

“随机播放这张专辑”
→ ALBUM collection randomize

“播放周杰伦全部歌曲”
→ ARTIST collection 正常播放
~~~

这样只避免无意义的大 Queue，不破坏正常 collection 语义。

## 19. 错误与失败策略

### 19.1 MPD-Server 不可达

HA entity 为 unavailable。

Qwen Tool 返回明确的 MPD-Server unavailable。

禁止 fallback 到 MPD 6600。

### 19.2 stale control_target / revision conflict

继续采用 MPD-Server 既有错误语义。

HA 可以刷新一次权威 state 后决定是否重试；非幂等写操作不无限自动重试。

### 19.3 搜索无结果

返回 total=0、items=[]；Qwen 直接说明没有找到。

### 19.4 歌手/专辑存在歧义

先让用户确认具体 artist/album group，不把模糊文本直接映射成错误 collection。

## 20. 性能原则

V1 不新增固定 Queue cap、Queue window 或 compact realtime。

只遵守：

1. 不把无范围“随机播放”解释成全曲库随机 Queue；
2. 无范围全曲库随机使用“随机挑 1 首 + 现有 AutoPlay”；
3. 带歌手/专辑/playlist/search 范围的随机播放保持该范围并使用 collection randomize；
4. 搜索点歌默认只播放最终确认的一首；
5. 搜索/推荐给 Qwen 只返回少量 metadata preview；
6. 用户明确要求“全部播放某集合”或“随机播放某个明确集合”时，可以正常 materialize 该完整 collection；普通搜索点歌和无范围全曲库随机不应无意义地创建大集合 Queue；
7. HA 复用现有 state/realtime，不做高频轮询；
8. 所有 mutation 继续经过 MPD-Server 原有 preflight / recovery；
9. 不为了提速删除 execution identity / reconciliation；
10. 不允许单个 LLM turn 无上限循环控制。

如果真实使用以后证明：

- /api/state snapshot 成为瓶颈；
- 50 首左右正常 collection 仍有不可接受延迟；
- 全曲库随机取一首时 /api/library/songs 成为明显成本；

再对对应问题做最小优化。

## 21. 文件/模块方向

Tivoo-AI-Assistant 仓库：

~~~text
homeassistant/custom_components/mpd_server/
├─ __init__.py
├─ manifest.json
├─ const.py
├─ config_flow.py
├─ client.py
├─ coordinator.py
├─ media_player.py
├─ services.py
├─ llm.py
├─ strings.json
└─ translations/
~~~

首版原则上不要求修改 MPD-Server。

只有实现时确认某个必要能力现有公开 API 无法安全表达，才在 MPD-Server 仓库补最小接口。

## 22. 分仓职责

### 22.1 MPD-Server

继续负责：

- Library；
- Search；
- Collection；
- Queue；
- Playback；
- AutoPlay；
- History；
- hardware volume；
- recovery；
- MPD execution。

它仍是唯一音乐业务控制权威。

### 22.2 Tivoo-AI-Assistant

新增：

- HA mpd_server integration；
- media_player；
- search / play_song / play_collection services；
- LLM Tools；
- Tivoo/Qwen 对这些 HA 能力的消费。

不复制 MPD-Server 核心业务逻辑。

## 23. 实施顺序

后续建议：

1. 合同矩阵：冻结 entity、service、LLM Tool、authority、随机范围和错误边界。
2. HA Client + ConfigFlow：连接现有 MPD-Server API。
3. media_player：状态与标准控制。
4. search / play_song / play_collection services。
5. LLM Tools：playback context、search、play song、play collection、full-library random。
6. Tivoo 本地快速路径。
7. Qwen MCP 多轮实测。
8. NAS 实机验收：单曲点播、歌手/专辑随机、全曲库随机、正常几十首 collection 和复杂口语。

只有实际实现证明现有 MPD-Server API 存在缺口时，再单独修改 MPD-Server。

## 24. 首版验收重点

至少验证：

- HA 代码不存在 MPD 6600 连接；
- 所有真实播放/Queue mutation 都经过 MPD-Server；
- MPD-Server 不可达时不会 fallback 直连；
- media_player 正确反映 current/play/pause/next/previous；
- “现在/上一首/下一首/剩余几首”来自真实 snapshot；
- 搜索 total 与 preview 数量不混淆；
- 搜索本身不修改 Queue；
- 搜索点歌只在确认后播放对应 song_id；
- 无范围“随机播放”不会把全曲库一次性建立成随机 Queue；
- 无范围随机是随机挑 1 首并继续现有全曲库 AutoPlay；
- “随机播放周杰伦”会把完整歌手 collection 随机排序后创建为 Queue，并保持现有 AutoPlay；
- “随机播放这张专辑”会把完整专辑 collection 随机排序后创建为 Queue，并保持现有 AutoPlay；
- 用户明确“播放某歌手全部歌曲”可正常使用 collection play；
- Qwen 每个真实 mutation 都经过 MPD-Server；
- 本地快速命令不必绕 Qwen；
- Guard、续聊、TTS、显示状态机不受影响。

## 25. 设计结论

本功能定义为：

> **MPD-Server 的 Home Assistant 适配层 + Qwen 对话工具面。**

V1 不重新设计 MPD-Server Queue，不增加固定 8 首限制、Queue window 或 compact realtime。

性能策略保持简单：

~~~text
普通搜索点歌
→ 确认一首
→ play song

无范围全曲库随机
→ 随机挑一首
→ play song
→ 现有全曲库 AutoPlay

随机播放某歌手/专辑
→ 解析完整限定 collection
→ 随机排序
→ 整体创建 Queue
→ 现有 AutoPlay 保持不变

明确全部播放某集合
→ 完整 collection 创建 Queue
→ 现有 AutoPlay 保持不变
~~~

这样既不会因为“全曲库随机”无意义地制造超长 Queue，也不会把全曲库 AutoPlay 错用到歌手、专辑等限定范围。MPD-Server 的 Queue、AutoPlay、recovery 和控制权威全部保持不变。
