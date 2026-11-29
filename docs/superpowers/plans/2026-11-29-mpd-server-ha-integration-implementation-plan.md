# MPD-Server Home Assistant Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Execution rule:** 按 **B1 → B10** 顺序执行。每个 Batch 必须在一个独立上下文中完成“读取设计/合同与 owning code → RED → 最小实现 → 聚焦测试 → 必要回归 → diff 复核 → 单独提交”，然后停止；不得在同一上下文顺手进入下一 Batch。
>
> **MPD-Server gap rule:** B1～B10 默认不修改 MPD-Server 仓库。若实现中出现现有 public API 无法满足的必要能力，必须停止当前 Batch，记录精确缺口和复现证据，先回到设计/合同层形成独立 addendum；禁止在 Tivoo-AI-Assistant Batch 中顺手修改 MPD-Server。

**Goal:** 在 Home Assistant 中新增独立 `mpd_server` 自定义集成，把现有 MPD-Server 的权威状态、标准播放控制、搜索/集合播放与硬件音量映射为标准 `media_player`、少量 HA services 和 Assist MCP LLM Tools，并让 Tivoo 对明确高频音乐命令走本地快速路径、复杂音乐语言继续经 Qwen 调用同一能力面。

**Architecture:** HA 只作为 MPD-Server 的轻量适配层。单一 `MPDServerClient` 负责 HTTP/WebSocket，`MPDServerCoordinator` 保存最近一次权威 FullStateSnapshot 并由 realtime invalidate 驱动刷新；media_player、services 和 LLM Tools 共用同一 client/coordinator，不建立第二份 Queue 权威。Tivoo 只在已有 local-first 路由中增加四类明确快捷命令；复杂搜索、范围随机、多轮确认继续使用现有 Qwen → HA Assist MCP。

**Tech Stack:** Home Assistant 2026.11 custom integration、Python 3.14、aiohttp/Home Assistant client session、HA DataUpdateCoordinator、MediaPlayerEntity、probatio LLM Tools、HA native `/api/mcp/assist`、Qwen Audio Agent 2.1.0 Frontend MCP、pytest-homeassistant、现有 MPD-Server FastAPI API。

**Spec:**
- `docs/superpowers/specs/2026-11-29-mpd-server-ha-integration-design.md`
- `docs/superpowers/specs/2026-11-29-mpd-server-ha-integration-contract-matrix.md`

**Dependency references:**
- `docs/superpowers/specs/2026-11-09-p4-ha-mcp-tool-contract-matrix.md`
- `docs/superpowers/specs/2026-11-25-p6-8-b8-8-stt-local-intent-qwen-text-contract-matrix.md`
- `docs/superpowers/specs/2026-11-22-p6-8-b8-1-qwen-realtime-contract-matrix.md`
- `deploy/nas/qwen/README.md`

## Global Constraints

- MPD-Server 是唯一音乐业务控制权威；HA/Qwen/Tivoo **禁止直连 MPD 6600**，禁止 MPD fallback。
- V1 不修改 MPD-Server QueueManager、PlaybackService、AutoPlay、RealtimeCoordinator 或 MPD adapter；真实 API 缺口按上方 gap rule 单独处理。
- V1 不新增固定 Queue cap、Queue window、compact realtime，也不为普通 20～50 首 collection 做截断。
- HA 启动/恢复使用 `GET /api/state`；`WS /api/realtime` 首包 snapshot 可直接采用，后续 invalidate 必须触发权威 state refresh，不能把 invalidate 当完整状态。
- HA 不高频轮询；断线低频重连并重新读取 state。
- 所有 MPD-Server mutation 都必须携带 `Idempotency-Key`。一次逻辑操作的 transport retry 复用同 key + 同 payload；用户新操作或刷新 target 后改变 payload 必须使用新 key。
- `resume` 和 HA 暴露的 `seek` 使用最新合法 `playback_observation.control_target`；不得用无 target 兼容路径绕过保护。
- 普通搜索点歌使用 `POST /api/playback/songs/{song_id}/play`，保留正常现有 Queue 语义。
- 无范围“随机播放”必须随机挑一个 AVAILABLE song，再使用 `POST /api/playback/tracks/{song_id}/play` 建立新 TRACK context，清掉旧 pending，并继续 MPD-Server 原有全曲库 AutoPlay。
- 明确歌手/专辑/playlist/genre/tag/search 范围的随机/全部播放必须使用 `POST /api/playback/collections/play`；randomize 只改变该 collection 顺序。
- 搜索、推荐、preview 不修改 Queue；LLM result 不返回完整 Queue、完整 library、完整 group song_ids 或 lyrics。
- search `preview_limit` 默认 3，合法范围 1..5；`total` 是 canonical search collection 的 AVAILABLE 匹配数，不是 preview 数量。
- LLM Tools 只注册到 Assist API；不新建 MCP Server，不增加任意 HA service 调用工具。
- local-first → Qwen fallback、Target Speaker Guard、Sherpa、Qwen audio、TTS、follow-up、显示状态机均保持原有 owner/生命周期。
- Tivoo/S3/Classic 不新增音乐 PCM、MPD 或 Queue 同步协议。
- Qwen MCP 继续使用显式 allowlist；不得删除 allowlist 或启用通配绕过工具发现问题。
- 每个 Batch 只提交本批 owning files；发现跨批合同缺陷时回到 owning Batch 修正。

## File Structure

新增模块职责固定为：

- `homeassistant/custom_components/mpd_server/manifest.json`：HA integration metadata；不声明 MPD 协议依赖。
- `homeassistant/custom_components/mpd_server/const.py`：domain、配置键、默认 port=8000、service/tool 常量。
- `homeassistant/custom_components/mpd_server/client.py`：唯一 MPD-Server HTTP/WebSocket client、wire 校验、错误模型、mutation idempotency。
- `homeassistant/custom_components/mpd_server/coordinator.py`：FullStateSnapshot owner、epoch/sequence、realtime loop、invalidate→refresh、availability。
- `homeassistant/custom_components/mpd_server/config_flow.py`：host/port/可选 name；不配置 MPD host/password/6600。
- `homeassistant/custom_components/mpd_server/__init__.py`：config-entry runtime、client/coordinator 生命周期、platform/services 注册。
- `homeassistant/custom_components/mpd_server/media_player.py`：标准播放实体、control_target 保护、hardware volume 映射。
- `homeassistant/custom_components/mpd_server/services.py`：search/play_song/play_collection 注册及共享业务 helpers；random-library helper 仅供 LLM。
- `homeassistant/custom_components/mpd_server/services.yaml`：三个公共 HA services 描述。
- `homeassistant/custom_components/mpd_server/llm.py`：五个 Assist LLM Tools；只做 schema、共享 helper 调用、结果裁剪。
- `homeassistant/custom_components/mpd_server/translations/en.json`：config/service 最小翻译，沿用仓库现有 custom integration 约定。
- `homeassistant/custom_components/tivoo/local_music.py`：纯文本高置信音乐快捷命令匹配与标准 media_player service 分派；不拥有 MPD client。
- `homeassistant/custom_components/tivoo/assist_satellite.py`：只在现有 local route 前接入 `local_music`，不改 STT/Qwen/TTS owner。
- `deploy/nas/qwen/README.md`：记录 mpd_server 五个 Tool 的 production allowlist 规则；真实配置仍以 NAS `tools/list` 为准。

测试职责固定为：

- `tests/homeassistant/custom_components/mpd_server/test_client.py`
- `tests/homeassistant/custom_components/mpd_server/test_config_flow.py`
- `tests/homeassistant/custom_components/mpd_server/test_coordinator.py`
- `tests/homeassistant/custom_components/mpd_server/test_media_player.py`
- `tests/homeassistant/custom_components/mpd_server/test_services.py`
- `tests/homeassistant/custom_components/mpd_server/test_llm.py`
- `tests/homeassistant/custom_components/mpd_server/test_acceptance.py`
- `tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py`

## Review Focus

1. **realtime invalidate 与 refresh 竞态导致状态倒退**：B2 必须覆盖同 epoch 乱序 sequence、连续 invalidate coalesce、epoch 切换、WS 断线后旧消息迟到。
2. **HTTP response 丢失造成 mutation 重复执行**：B1 必须证明同一次 transport retry 使用同一个 `Idempotency-Key` 和完全相同 payload；新逻辑调用生成新 key。
3. **从 scoped collection 切“随机播放”仍沿用旧 pending**：B4/B7 必须从预先存在 artist Queue 的状态验证 random-library 使用 `/tracks/{id}/play`，而不是 `/songs/{id}/play`。
4. **搜索 total/preview/group identity 混淆**：B4/B5 必须覆盖 group 有大量成员、direct song_ids 为空、preview_limit=3 时仍返回真实 total，且 group 不泄露 song_ids。
5. **stale seek target 错误作用到新歌曲**：B3 必须模拟 409 后 current occurrence 已变化，确认 seek 不重试到新 queue_item；resume 在刷新后仍 paused 时才允许用新 target 再试一次。

---

## B1: MPDServerClient 与幂等/错误边界

**本批目标：** 只建立纯 HTTP/WebSocket client 和 wire/error/idempotency 契约。此批不注册 HA entity/service，不创建 coordinator，不碰 Tivoo/Qwen。

**Files:**
- Create: `homeassistant/custom_components/mpd_server/const.py`
- Create: `homeassistant/custom_components/mpd_server/client.py`
- Create: `tests/homeassistant/custom_components/mpd_server/test_client.py`

**Interfaces:**
- `class MPDServerError(Exception)`
  - `status: int | None`
  - `code: str`
  - `message: str`
  - `details: object | None`
- `class MPDServerClient`
  - `__init__(session: aiohttp.ClientSession, host: str, port: int)`
  - `async_get_state() -> dict[str, Any]`
  - `async_realtime_messages() -> AsyncIterator[dict[str, Any]]`
  - `async_pause() -> dict | None`
  - `async_resume(target: Mapping[str, Any]) -> dict`
  - `async_next() -> dict | None`
  - `async_previous() -> dict | None`
  - `async_seek(seconds: float, target: Mapping[str, Any]) -> dict | None`
  - `async_set_hardware_volume(volume_percent: int) -> dict`
  - `async_search(query: str) -> dict`
  - `async_search_results(query: str) -> dict`
  - `async_get_song(song_id: str) -> dict`
  - `async_list_songs() -> dict`
  - `async_build_collection(source_type: str, *, source_id: str | None = None, query: str | None = None) -> dict`
  - `async_play_song(song_id: str) -> dict`
  - `async_start_track(song_id: str) -> dict`
  - `async_play_collection(source_type: str, *, source_id: str | None = None, query: str | None = None, randomize: bool = False) -> dict | None`

**Implementation decisions:**
- URL 用 `yarl.URL.build(scheme="http", host=host, port=port)` 或等价安全 builder，必须正确处理 IPv4/hostname/IPv6，不手工字符串拼 IPv6 brackets。
- read request 不携带 Idempotency-Key。
- 所有 mutation 在 client 内部生成一次 UUID key；client 允许 **最多一次** 仅 transport 类 retry，并复用同 key、method、path、serialized body。
- HTTP 4xx/5xx 同时兼容当前服务端 `{"error": {...}}`（middleware）与 `{"detail": {...}}`（FastAPI endpoint exception）两种结构；转换为 `MPDServerError` 并保留 status/code/message/details。非 JSON/连接错误不得伪造业务 code。
- `POST /api/library/collections` 是 read-like server collection build，真实 middleware 对该路径豁免 Idempotency-Key；仅用于 B4 的服务端权威 emptiness preflight。
- client 不做业务层 target refresh、search preview、random choice、Queue 推演。

- [ ] **Step 1: 写 RED client wire tests**
  - GET `/api/state`、search/search_results/song/list_songs、realtime URL/path 正确。
  - pause/resume/next/previous/seek/volume/play_song/start_track/play_collection 的 method/path/body 正确。
  - resume body 精确 `{"target": ...}`；seek 精确含 `seconds + target`。
  - build_collection 不发送 Idempotency-Key；其它 mutation 必须发送。
  - IPv6 host 生成合法 URL。

- [ ] **Step 2: 写 RED idempotency/error tests**
  - 同一 mutation 首次发生 connection reset/transport failure 时，第二次 attempt 的 key 与 payload 完全相同。
  - 两次独立 `async_next()` 产生不同 key。
  - HTTP 409 `PLAYBACK_TARGET_CONFLICT` 不在 client 内自动重试。
  - HTTP 409 `IDEMPOTENCY_KEY_CONFLICT`、404、502、503 保留 code/status/details。
  - 非 JSON 5xx 与 socket failure 映射为可区分 transport/unavailable 错误，不变成 success/null。

- [ ] **Step 3: 运行 RED**

Run:
```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server/test_client.py -q
```

Expected: FAIL because `mpd_server.client` does not exist.

- [ ] **Step 4: 最小实现 client**
  - 只实现上述接口与 bounded retry。
  - 不增加第三方 HTTP dependency；复用 HA 已有 aiohttp。
  - 不缓存 Queue/library，不实现 MPD protocol。

- [ ] **Step 5: GREEN + import check**

Run:
```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server/test_client.py -q
PYTHONPATH=homeassistant .venv/bin/python -m compileall -q homeassistant/custom_components/mpd_server
```

Expected: PASS / exit 0.

- [ ] **Step 6: Diff review**
  - 搜索新增代码中不存在 `6600`、`python-mpd`、`MPDClient`。
  - 确认 transport retry 只有 1 次，且业务 409 不重试。
  - `git diff --check`。

- [ ] **Step 7: Commit**

```bash
git add homeassistant/custom_components/mpd_server/const.py \
        homeassistant/custom_components/mpd_server/client.py \
        tests/homeassistant/custom_components/mpd_server/test_client.py
git commit -m "feat(mpd-server): add authoritative api client"
```

**Stop after this commit.**

---

## B2: Config Entry + Coordinator + Realtime 状态同步

**本批目标：** 建立可加载的 `mpd_server` integration runtime，完成 host/port/name 配置、初始 state、WS snapshot、invalidate→state refresh、epoch/sequence 与 unavailable 恢复。此批不创建 media_player，不注册业务 services/LLM Tools。

**Files:**
- Create: `homeassistant/custom_components/mpd_server/manifest.json`
- Create: `homeassistant/custom_components/mpd_server/config_flow.py`
- Create: `homeassistant/custom_components/mpd_server/coordinator.py`
- Create: `homeassistant/custom_components/mpd_server/__init__.py`
- Create: `homeassistant/custom_components/mpd_server/translations/en.json`
- Create: `tests/homeassistant/custom_components/mpd_server/test_config_flow.py`
- Create: `tests/homeassistant/custom_components/mpd_server/test_coordinator.py`

**Interfaces:**
- const:
  - `DOMAIN = "mpd_server"`
  - `CONF_HOST = "host"`
  - `CONF_PORT = "port"`
  - `CONF_NAME = "name"`
  - `DEFAULT_PORT = 8000`
  - `DEFAULT_NAME = "MPD Server"`
- `class MPDServerCoordinator(DataUpdateCoordinator[dict[str, Any]])`
  - `async_start() -> None`
  - `async_stop() -> None`
  - `async_refresh_authoritative() -> None`
  - `snapshot -> dict | None`
- runtime:
  - `hass.data[DOMAIN][entry.entry_id] = {"client": client, "coordinator": coordinator, "name": name}`

**Coordinator rules:**
- entry setup 创建 client/coordinator 后执行一次普通 `async_refresh()`；首次不可达不阻止 entry 加载，coordinator 保持 `last_update_success=False`，后续 entity 可呈 unavailable。
- background realtime task 持续运行；断线采用 bounded backoff（1 s → 2 s → 5 s，之后保持 5 s），每次重连前/成功后重新读取一次 `/api/state`。
- WS `type=snapshot`：
  - 新 epoch：直接替换缓存。
  - 同 epoch 且 sequence >= 当前：替换。
  - 同 epoch 较旧 sequence：忽略。
- WS `type=invalidate`：
  - 只接受协议版本 1、合法 epoch/sequence。
  - 新 epoch 或 sequence 大于当前 waterline 才触发 refresh。
  - 多个连续 invalidate 通过 coordinator refresh coalescing 合并，不并发 GET state。
- refresh 得到的 state 自身 `epoch/sequence` 仍需防倒退。
- WS failure 不立即把一个刚成功 GET 的 coordinator 标死；真正 GET state 失败时 `last_update_success=False`。

- [ ] **Step 1: Config Flow RED**
  - user form 只有 host、port、可选 name。
  - port 默认 8000；name 默认 MPD Server。
  - empty host、bool/0/>65535 port 拒绝。
  - 不出现 MPD password/6600 字段。
  - 不要求配置时在线；合法 host/port 即可创建 entry。

- [ ] **Step 2: Coordinator RED**
  - 首次 GET state 成功保存 snapshot。
  - 首次 GET state 失败仍可构造 runtime，`last_update_success=False`。
  - WS snapshot 更新 data。
  - invalidate 触发一次 GET；连续多个 invalidate coalesce。
  - 同 epoch stale sequence 不倒退。
  - epoch 改变后旧 epoch 迟到 invalidate/snapshot 不污染新 data。
  - WS disconnect → bounded reconnect → GET state 恢复 available。
  - unload 取消 realtime task 且没有 pending reconnect。

- [ ] **Step 3: 运行 RED**

```bash
./scripts/test-ha.sh \
  tests/homeassistant/custom_components/mpd_server/test_config_flow.py \
  tests/homeassistant/custom_components/mpd_server/test_coordinator.py -q
```

- [ ] **Step 4: 实现 integration runtime**
  - 使用 `async_get_clientsession(hass)` 创建共享 session。
  - 不自行 close HA session。
  - setup/unload 只管理 coordinator task。
  - B2 暂不 forward media_player platform；B3 再加入。

- [ ] **Step 5: GREEN + lifecycle regression**

```bash
./scripts/test-ha.sh \
  tests/homeassistant/custom_components/mpd_server/test_config_flow.py \
  tests/homeassistant/custom_components/mpd_server/test_coordinator.py -q
PYTHONPATH=homeassistant .venv/bin/python -m compileall -q homeassistant/custom_components/mpd_server
```

- [ ] **Step 6: Diff review**
  - 无 polling timer/update_interval。
  - 无 MPD protocol/6600 fallback。
  - backoff 最大 5 s，不建立多个 realtime task。
  - `git diff --check`。

- [ ] **Step 7: Commit**

```bash
git add homeassistant/custom_components/mpd_server \
        tests/homeassistant/custom_components/mpd_server/test_config_flow.py \
        tests/homeassistant/custom_components/mpd_server/test_coordinator.py
git commit -m "feat(mpd-server): add ha runtime and realtime coordinator"
```

**Stop after this commit.**

---

## B3: 标准 media_player.mpd_server

**本批目标：** 只完成标准 media_player 状态、播放控制、guarded resume/seek 和 hardware volume。此批不做 search/collection/LLM/Tivoo 路由。

**Files:**
- Create: `homeassistant/custom_components/mpd_server/media_player.py`
- Modify: `homeassistant/custom_components/mpd_server/__init__.py`
- Modify: `homeassistant/custom_components/mpd_server/manifest.json`（仅必要 platform metadata 时）
- Create: `tests/homeassistant/custom_components/mpd_server/test_media_player.py`

**Interfaces:**
- `class MPDServerMediaPlayer(CoordinatorEntity[MPDServerCoordinator], MediaPlayerEntity)`
- unique id 使用 config entry id；name 使用 entry `name`。
- entity 的 state/current metadata 全部读 coordinator snapshot。
- volume feature 只有 hardware volume snapshot 表示当前可用且 percent 非 null 时才暴露。
- public HA methods:
  - `async_media_play()`
  - `async_media_pause()`
  - `async_media_next_track()`
  - `async_media_previous_track()`
  - `async_media_seek_position(position: float)`
  - `async_set_volume_level(volume: float)`

**Control decisions:**
- PLAYING + media_play → no-op。
- PAUSED/STOPPED + media_play：
  1. 从最新 snapshot 取 control_target。
  2. target 缺失时 refresh 一次。
  3. refresh 后仍无 target → `HomeAssistantError`。
  4. resume 409 后 refresh；若新 state 已 PLAYING → 视为用户目标已经达成；若仍 PAUSED 且有新 target → 使用新 target、新 logical request 再试 **一次**；其它状态失败。
- seek：
  1. 保存原 target.queue_item_id。
  2. target 缺失先 refresh 一次。
  3. 409 后 refresh；只有新 target 的 queue_item_id 与原 occurrence 相同才允许新 logical request 再试一次。
  4. occurrence 已变 → 明确失败，不把旧 seek 施加到新歌。
- volume 0.0..1.0 clamp 后四舍五入到 0..100；最终 coordinator refresh/readback 决定显示值。
- STOPPED 映射 `idle`；server unavailable 映射 unavailable。
- 不实现 `play_media`。

- [ ] **Step 1: 写 RED state/metadata tests**
  - PLAYING/PAUSED/STOPPED/unavailable 映射。
  - title/artists/album/duration/position 使用 current_song + observation；`media_position_updated_at` 使用权威 observation 的 `observed_at`（若缺失则不伪造本地时间）。
  - previous/next 不作为 entity 本地状态推演。
  - hardware volume unavailable 时不伪造 0。

- [ ] **Step 2: 写 RED control_target tests**
  - playing media_play no request。
  - paused + target resume 成功。
  - target missing refresh 一次后成功/失败。
  - resume 409 → paused 新 target 最多再试一次。
  - resume 409 → refresh 已 playing 不重复副作用。
  - seek 409 + same queue_item 重试；queue_item 改变不重试。
  - pause/next/previous 精确调用 client。
  - volume 0.51 → 51，服务端 readback 驱动显示。

- [ ] **Step 3: RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server/test_media_player.py -q
```

- [ ] **Step 4: 实现 entity 并 forward platform**
  - `__init__.py` 从本批开始 forward `Platform.MEDIA_PLAYER`。
  - entity 监听 coordinator update；不自建 polling。

- [ ] **Step 5: GREEN + B1/B2 regression**

```bash
./scripts/test-ha.sh \
  tests/homeassistant/custom_components/mpd_server/test_client.py \
  tests/homeassistant/custom_components/mpd_server/test_coordinator.py \
  tests/homeassistant/custom_components/mpd_server/test_media_player.py -q
```

- [ ] **Step 6: Diff review**
  - 搜索 `async_media_play` 不存在随机选歌/第一首逻辑。
  - seek 没有无-target fallback。
  - `git diff --check`。

- [ ] **Step 7: Commit**

```bash
git add homeassistant/custom_components/mpd_server \
        tests/homeassistant/custom_components/mpd_server/test_media_player.py
git commit -m "feat(mpd-server): add guarded media player entity"
```

**Stop after this commit.**

---

## B4: Search / Play Song / Play Collection Services + Random Library Helper

**本批目标：** 建立标准 media_player 无法表达的业务面，并把搜索裁剪、collection preflight 和 full-library random 的真实语义集中到可被 B5 LLM Tools 共用的 helper。此批不注册 LLM Tools。

**Files:**
- Create: `homeassistant/custom_components/mpd_server/services.py`
- Create: `homeassistant/custom_components/mpd_server/services.yaml`
- Modify: `homeassistant/custom_components/mpd_server/__init__.py`
- Modify: `homeassistant/custom_components/mpd_server/translations/en.json`
- Create: `tests/homeassistant/custom_components/mpd_server/test_services.py`

**Interfaces:**
- `async_search_music(client: MPDServerClient, query: str, preview_limit: int) -> dict[str, Any]`
- `async_play_song(client: MPDServerClient, song_id: str) -> dict[str, Any]`
- `async_play_collection(client: MPDServerClient, source_type: str, *, source_id: str | None = None, query: str | None = None, randomize: bool = False) -> dict[str, Any]`
- `async_random_library_play(client: MPDServerClient, *, chooser: Callable[[Sequence[str]], str] | None = None) -> dict[str, Any]`
- HA public services:
  - `mpd_server.search`
  - `mpd_server.play_song`
  - `mpd_server.play_collection`

**Service selection rule:**
- public service schema 不增加 entry_id。运行时若恰好一个 loaded `mpd_server` entry，使用它；0 个或 >1 个时明确报错，不猜目标。
- 这不限制未来多 entry，只避免 V1 service 默选错误服务器。

**Search algorithm:**
1. trim query；空白拒绝。
2. `client.async_search(query)` 取得 canonical ordered `song_ids`。
3. `total = len(song_ids)`；它是唯一 total。
4. 只对前 `preview_limit` IDs 最多并发读取 5 个 song metadata。
5. `client.async_search_results(query)` 取得真实 group identities。
6. group output 只保留 `kind/source_id/name/song_count=len(song_ids)`，不得返回 group song_ids。
7. result: `query,total,preview,has_more,groups`。

**Collection algorithm:**
- V1 source types：ARTIST、ALBUM、PLAYLIST、FAVORITES、GENRE、TAG、SEARCH。
- 先用 `async_build_collection(..., randomize=False)` 做服务端权威 emptiness preflight。
- `song_ids=[]` → 返回 `{"status":"no_match", ...}`，不发送 playback mutation。
- 非空 → 单次 `async_play_collection(... randomize=...)`。
- 不把 preflight song_ids 返回给 HA service caller/LLM。

**Random library algorithm:**
1. `GET /api/library/songs`。
2. 只保留 `availability_status=="AVAILABLE"` 且有 `song_id`。
3. 空集合 → `status=no_match`，无 mutation。
4. chooser 仅选 **一个** song_id；生产默认 `secrets.choice`。
5. 调 `client.async_start_track(song_id)` → `POST /api/playback/tracks/{id}/play`。
6. 禁止调用 `async_play_song` 或 `LIBRARY collection randomize`。

- [ ] **Step 1: Search RED**
  - canonical search 有 50 IDs、preview_limit=3 → total=50、preview=3、has_more=true。
  - search_results direct song_ids 为空但 artist group 50 首时 total 仍取 canonical 50。
  - group 输出有 source_id/song_count，无 song_ids。
  - preview song metadata 最多读取 limit 个。
  - preview_limit 0/6、empty query 拒绝。
  - search 不发送任何 mutation。

- [ ] **Step 2: play_song/play_collection RED**
  - play_song 只接受 song_id，调用 `/songs/{id}/play`。
  - ARTIST/ALBUM/etc 参数规则正确。
  - empty collection preflight 不调用 playback。
  - non-empty collection 只调用一次 `/collections/play`，不拆 N 个 song mutation。
  - source type LIBRARY/SONGS/YEAR 被 V1 schema 拒绝。

- [ ] **Step 3: random-library RED**
  - library mixed AVAILABLE/MISSING/UNREADABLE 只从 AVAILABLE 选择。
  - chooser 确定选 song-b 时只调用 `async_start_track("song-b")`。
  - 明确断言 `async_play_song` 未调用。
  - 空 library no_match 无 mutation。

- [ ] **Step 4: RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server/test_services.py -q
```

- [ ] **Step 5: 实现 helpers + services**
  - services 注册/卸载遵循 loaded entry 生命周期。
  - search 使用 `SupportsResponse.ONLY`。
  - play_song/play_collection 可返回最小 response data，但不得宣称物理音频“已播放完成”；只报告服务端已确认的 playback/queue fact。
  - random_library 不注册公共 HA service，仅供 B5 Tool。

- [ ] **Step 6: GREEN + client regression**

```bash
./scripts/test-ha.sh \
  tests/homeassistant/custom_components/mpd_server/test_client.py \
  tests/homeassistant/custom_components/mpd_server/test_services.py -q
```

- [ ] **Step 7: Diff review**
  - 搜索没有 Queue mutation。
  - random-library 路径 grep 必须出现 `async_start_track`，不得出现 `async_play_song`。
  - collection helper 不自行排序/去重成员。
  - `git diff --check`。

- [ ] **Step 8: Commit**

```bash
git add homeassistant/custom_components/mpd_server \
        tests/homeassistant/custom_components/mpd_server/test_services.py
git commit -m "feat(mpd-server): add search and collection services"
```

**Stop after this commit.**

---

## B5: Assist MCP LLM Tools

**本批目标：** 用 HA LLM Tools 平台暴露五个有界音乐工具；全部复用 B4 helper/coordinator，不实现第二套搜索或控制逻辑，不改 Qwen runtime。

**Files:**
- Create: `homeassistant/custom_components/mpd_server/llm.py`
- Create: `tests/homeassistant/custom_components/mpd_server/test_llm.py`
- Modify: `deploy/nas/qwen/README.md`（只增加 mpd_server allowlist 说明；不写 token/地址）

**Tools:**
- `mpd_server__get_playback_context`
- `mpd_server__search_music`
- `mpd_server__play_song`
- `mpd_server__play_collection`
- `mpd_server__random_library_play`

**Annotations:**
- get_playback_context/search_music：`read_only=True, destructive=False, idempotent=True, open_world=False`。
- 三个写 Tool：`read_only=False, destructive=False, idempotent=False, open_world=False`。
- `integration="mpd_server"`。
- 只在 `api_id == LLM_API_ASSIST` 返回 Tools。

**Playback context helper semantics:**
- current：snapshot current occurrence/song；无 current → null。
- previous：最大 negative position occurrence。
- next：最小 positive position occurrence。
- `queue_position = negative occurrence count + 1`，仅有 current 时返回。
- `queue_count = len(queue.items)`。
- `remaining = count(position > 0)`；不预测尚未 materialize 的 AutoPlay。
- current/previous/next metadata 只含 `song_id,title,artists,album`；必要时用已知 current_song，prev/next 最多各补一次 `get_song`。
- Tool result 不含完整 Queue。

**Tool descriptions 必须冻结：**
- search_music 明确 “preview count != total；不得虚构未返回歌曲”。
- play_song 明确 song_id 必须来自 MPD Tool 结果，不能把歌名当 ID。
- play_collection 明确 scoped random 必须保留 ARTIST/ALBUM/etc scope；source_id 来自真实 group。
- random_library_play 明确只用于用户没有指定任何歌手/专辑/playlist/search 范围的全曲库随机。
- multi-turn 上下文丢失时重新 search，不猜旧 ID。

- [ ] **Step 1: Tool discovery/permission RED**
  - entry 未加载时五个 Tool 不存在；加载后 Assist API 可见；unload 后消失。
  - management API 不额外注册这些 Tool。
  - integration/name/annotations 精确。

- [ ] **Step 2: playback context RED**
  - Queue positions `-2,-1,0,1,2` → previous=-1、next=1、position=3、count=5、remaining=2。
  - 无 current 时 current/position null。
  - future AutoPlay 未 materialize 不计 remaining。
  - result 不含 `queue.items`。

- [ ] **Step 3: search/play Tool RED**
  - search Tool 复用 B4 helper，50 total/3 preview 不混淆。
  - play_song 只把真实 ID 交给 helper。
  - play_collection schema 限制 V1 source types 和 source_id/query 关系。
  - random library Tool 调 B4 random helper。
  - helper error 传播为 Tool error，不包装成成功文字。

- [ ] **Step 4: HA native MCP endpoint regression RED/GREEN boundary**
  - 使用现有 `async_get_api_instance(... LLM_API_ASSIST ...)` 测试 tools/list 和 async_call_tool。
  - 不新建自定义 HTTP route。

- [ ] **Step 5: 运行 RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server/test_llm.py -q
```

- [ ] **Step 6: 实现 llm.py**
  - 使用现有 Tivoo `llm.py` 的 probatio/ToolResult 模式。
  - Tool 只调用 coordinator/B4 helpers。
  - 不把完整 server error payload/traceback 返回 MCP。

- [ ] **Step 7: 更新 Qwen 部署文档**
  - 增加五个 raw HA tool name；说明生产仍必须先以 NAS `tools/list` 核对 exact name 后加入实际 allowlist。
  - 保留现有每工具 `maxCallsPerTurn=2` 默认，不扩大为无界。
  - 不修改 sample token/secret，不删除已有 Tivoo/HA 工具策略。

- [ ] **Step 8: GREEN + P4 MCP regression**

```bash
./scripts/test-ha.sh \
  tests/homeassistant/custom_components/mpd_server/test_llm.py \
  tests/homeassistant/custom_components/tivoo/test_tivoo_p4b5_mcp_http.py -q
```

- [ ] **Step 9: Diff review**
  - `llm.py` 不包含 `aiohttp`/MPD endpoint 字符串。
  - 不新增 MCP Server route。
  - `git diff --check`。

- [ ] **Step 10: Commit**

```bash
git add homeassistant/custom_components/mpd_server/llm.py \
        tests/homeassistant/custom_components/mpd_server/test_llm.py \
        deploy/nas/qwen/README.md
git commit -m "feat(mpd-server): expose bounded assist tools"
```

**Stop after this commit.**

---

## B6: Tivoo 本地音乐快速路径

**本批目标：** 在现有 local-first router 中只增加最明确的“上一首/下一首/暂停/继续播放”快捷路径，直接调用标准 `media_player` service。此批不让 Tivoo 直连 mpd_server client，不修改 Qwen fallback。

**Files:**
- Create: `homeassistant/custom_components/tivoo/local_music.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py`
- Reuse regression: `tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py`

**V1 exact phrase set after trim + removing terminal `。！？!?`:**
- next: `下一首`、`下一曲`
- previous: `上一首`、`上一曲`
- pause: `暂停`、`暂停播放`
- play/resume: `继续播放`、`恢复播放`
- 不接受单独“继续”、不接受“随机播放”、不接受“下一首是什么”等需要语义理解的句子。

**Interfaces:**
- `normalize_music_quick_text(text: str) -> str`
- `match_music_quick_command(text: str) -> str | None` 返回 `next|previous|pause|play`。
- `async_handle_music_quick_command(hass, text: str, *, context: Context) -> Literal["success", "error"] | None`
- `local_music.py` 不导入 `assist_satellite.LocalRouteResult`；`assist_satellite.py` 负责把 `success/error` 映射为既有 `LocalRouteResult`，避免循环依赖。
- 运行时通过 entity registry/state machine 查找 **恰好一个** loaded `platform=="mpd_server"` 的 media_player entity：
  - 0 个或 >1 个 → 返回 None，继续原 sentence/local-intent/Qwen 路径。
  - entity unavailable → 返回 None，不本地宣称成功。
- 命中后调用标准 service：
  - next → `media_player.media_next_track`
  - previous → `media_player.media_previous_track`
  - pause → `media_player.media_pause`
  - play → `media_player.media_play`
- `local_music` service 成功返回 `"success"`；`assist_satellite` 映射为 `LocalRouteResult(True, "", False, "action_done")`，沿用现有 S3 本地成功 ACK。
- `local_music` service 业务失败返回 `"error"`；`assist_satellite` 映射为 `LocalRouteResult(True, "", False, "error")`，沿用现有失败 ACK；不再发送给 Qwen 重复执行。
- 非命中 → None，完全保持原路由。

- [ ] **Step 1: Pure matcher RED**
  - 上述 8 个 phrase 命中。
  - “继续”“随机播放”“随机播放周杰伦”“下一首是什么”“搜索周杰伦”不命中。
  - terminal punctuation/首尾空白可归一化。

- [ ] **Step 2: Router RED**
  - exactly-one mpd_server entity：调用正确 media_player service + 原 turn Context。
  - 0 个 / 2 个 / unavailable → None。
  - service HomeAssistantError → local error，不触发 Qwen。
  - successful local command 不创建 Qwen turn/tool call。

- [ ] **Step 3: 运行 RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py -q
```

- [ ] **Step 4: 最小接入**
  - 在 `_async_route_local_transcript` 空文本检查之后、sentence trigger 之前调用 quick route。
  - 不改 sentence/local intent/Qwen 的原有顺序和代码。
  - local_music 不 import `custom_components.mpd_server.client`。

- [ ] **Step 5: GREEN + local/Qwen regression**

```bash
./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py \
  tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py \
  tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py \
  tests/homeassistant/custom_components/tivoo/test_control_center_local_tools.py -q
```

- [ ] **Step 6: Diff review**
  - MIC PCM/STT/Qwen audio/Guard 文件无改动。
  - quick route 只调用 standard media_player services。
  - `git diff --check`。

- [ ] **Step 7: Commit**

```bash
git add homeassistant/custom_components/tivoo/local_music.py \
        homeassistant/custom_components/tivoo/assist_satellite.py \
        tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py
git commit -m "feat(tivoo): add local mpd quick controls"
```

**Stop after this commit.**

---

## B7: 跨层自动化验收与故障注入

**本批目标：** 不扩展功能，只建立从 mocked MPD-Server wire → HA coordinator/entity/service/LLM Tool → Tivoo local route 的合同验收，覆盖最危险的组合行为。修复只能落在对应 owning file，不新增功能面。

**Files:**
- Create: `tests/homeassistant/custom_components/mpd_server/test_acceptance.py`
- Modify only if tests expose defects: owning files from B1～B6

**Acceptance scenarios:**
1. **State/realtime：** 初始 snapshot → invalidate → authoritative refresh → entity state/current 更新；stale sequence 不倒退。
2. **Idempotency：** next transport response 丢失 → same key replay；独立第二次 next → new key。
3. **Guarded seek：** seek 409 后 occurrence 改变 → 不把 seek 发到新歌。
4. **Search：** 50 results / 3 preview / artist group identity；search 后 Queue revision 不变。
5. **Point play：** 搜索确认 song → `/songs/{id}/play`，不调用 collection。
6. **Random-library critical regression：** 初始 Queue 是 ARTIST collection 且有 pending；“随机播放” helper 必须走 `/tracks/{id}/play`，旧 pending 在 server fixture 中消失；不得走 `/songs/{id}/play`。
7. **Scoped random：** `play_collection(ARTIST, id, randomize=true)` 一次完整 collection mutation，不能调用 random-library。
8. **Playback context：** tool previous/next/count/remaining 只来自真实 snapshot。
9. **Tivoo local hit：** “下一首”调用 standard media_player 后 local ACK path；Qwen bridge 未调用。
10. **复杂口语 miss：** “下一首如果还是这个歌手就再跳一个”不被 quick route 吃掉，保持 Qwen path。

- [ ] **Step 1: 建立测试内 fake MPD-Server**
  - 使用 aiohttp pytest server/fixture 或现有测试 harness 可用的等价本地 HTTP+WS stub。
  - fixture 只实现本计划需要的真实 paths/schema；不复制服务端业务逻辑超过测试所需状态变化。

- [ ] **Step 2: 写上述 10 组 acceptance tests 并先运行**
  - 若全部因已有实现直接 PASS，也记录；若暴露 bug，先定位 owning Batch 再最小修复。
  - 不为了让测试通过修改合同。

- [ ] **Step 3: 聚焦 acceptance**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server/test_acceptance.py -q
```

- [ ] **Step 4: mpd_server 全量专项**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server -q
```

- [ ] **Step 5: Tivoo 关键非回归**

```bash
./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py \
  tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py \
  tests/homeassistant/custom_components/tivoo/test_assist_satellite.py \
  tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py \
  tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py -q
```

- [ ] **Step 6: Static contract checks**
  - `rg -n "6600|MPDClient|python-mpd" homeassistant/custom_components/mpd_server homeassistant/custom_components/tivoo/local_music.py` → 无实现命中。
  - `rg -n "tracks/.*/play|songs/.*/play|collections/play" homeassistant/custom_components/mpd_server` 人工核对三种语义 owner。
  - `git diff --check`。

- [ ] **Step 7: Commit acceptance**
  - 若仅新增测试：

```bash
git add tests/homeassistant/custom_components/mpd_server/test_acceptance.py
git commit -m "test(mpd-server): add cross-layer contract acceptance"
```

  - 若有修复，连 owning production file 一并提交，但 commit message 需指明实际修复语义。

**Stop after this commit.**

---

## B8: NAS HA 部署 + MPD-Server 非语音真实验收

**本批目标：** 首次进入真实部署，只验证 MPD-Server↔HA integration 本身。此批不修改 Qwen 配置、不要求真人语音、不修改 S3 firmware，把“HA 适配层是否真实可靠”与“Qwen 是否能消费工具”分开验收。

**Files:**
- Create after execution: `docs/superpowers/reports/2026-11-29-mpd-server-ha-deployment.md`
- Runtime deployment: real NAS HA `custom_components/mpd_server`
- Do not modify: Qwen production config, ESP32 firmware, MPD-Server code/database schema

**Preflight:**
- 工作区 clean except intentional current Batch，记录 branch commit。
- 读取真实 NAS 当前 HA 版本、custom component deployment path、MPD-Server public API URL/health。
- 备份 HA 当前同名 custom component（如存在）；不修改 MPD-Server 容器。
- 核对真实 MPD-Server API 仍包含 state/realtime/search/songs/tracks/collections/hardware-volume；接口缺失按 gap rule 停止。

- [ ] **Step 1: 部署 mpd_server integration 到 HA**
  - 只复制 `custom_components/mpd_server`。
  - reload/restart 使用项目现有 HA 部署方式。
  - 配置 host/port/name 指向真实 MPD-Server HTTP API；禁止填 MPD 6600。

- [ ] **Step 2: 实体/状态真实对照**
  - `media_player.mpd_server` loaded。
  - current song/play/pause/position/volume 与同一时刻 `GET /api/state` / hardware-volume 对照。
  - realtime 变化能够驱动 entity 更新，不依赖高频 polling。

- [ ] **Step 3: 标准控制真实验收**
  - pause/resume/next/previous/seek/volume 每项至少一次。
  - resume/seek 必须可从日志/请求证据确认携带 control_target。
  - 不使用其它真实 HA 设备实体。

- [ ] **Step 4: HA services 真实验收**
  - `mpd_server.search`：确认 total/preview/group identity，Queue revision 不因 search 改变。
  - `mpd_server.play_song`：使用明确 search 返回的 song_id。
  - `mpd_server.play_collection`：至少一个正常 artist/album collection；核对完整范围和 randomize。
  - 不在本批通过私有 helper 模拟 random-library；该语义留给 B9 MCP Tool 真测。

- [ ] **Step 5: unavailable/recovery**
  - 以最小可恢复方式临时阻断 MPD-Server HTTP API，确认 entity unavailable。
  - 恢复 API 后 coordinator 自动恢复 available/state。
  - 确认没有任何 6600 fallback 连接。

- [ ] **Step 6: 核对 Assist tools/list 但不改 Qwen**
  - 只读获取真实 `/api/mcp/assist` tools/list。
  - 五个 mpd_server raw Tool 名必须存在且无名称碰撞。
  - 记录实际 tool count；不把 count 当固定合同。

- [ ] **Step 7: 写 HA 部署报告**
  - 记录 HA/MPD-Server 版本、branch commit、配置非秘密字段、实体/services/tools discovery 和真实结果。
  - 不写 token、Authorization header、完整敏感环境。

- [ ] **Step 8: Commit report**

```bash
git add docs/superpowers/reports/2026-11-29-mpd-server-ha-deployment.md
git commit -m "docs(mpd-server): record ha deployment"
```

**Stop after this commit.**

---

## B9: Qwen MCP Allowlist + 非语音真实 Tool 验收

**本批目标：** 在 B8 已证明 HA integration 可靠后，只处理 Qwen Frontend MCP 工具发现、生产 allowlist 和直接 Tool 调用。此批不做真人语音、不修改 Tivoo/S3，不把 Qwen 配置问题与 HA integration 问题混在一起。

**Files:**
- Create: `docs/superpowers/reports/2026-11-29-mpd-server-qwen-mcp-deployment.md`
- Runtime config: existing NAS Qwen `frontend-mcp.json` allowlist
- Do not modify: HA mpd_server production code unless B8/B7 已有可重复软件 defect；ESP32 firmware；MPD-Server code

**Preflight:**
- 读取并备份真实 Qwen `frontend-mcp.json`、config env key names、Gateway version/patch hash；不输出 secret value。
- 确认现有 Frontend MCP private-HTTP 与 terminal-status patches 仍匹配锁定来源；hash 不符停止，不使用 fuzz。
- 再次读取真实 HA `/api/mcp/assist` tools/list，五个 exact raw name 必须存在。

- [ ] **Step 1: 更新生产 Qwen allowlist**
  - 只增加：
    - `mpd_server__get_playback_context`
    - `mpd_server__search_music`
    - `mpd_server__play_song`
    - `mpd_server__play_collection`
    - `mpd_server__random_library_play`
  - 保留全部既有 HA/Tivoo allowlist 项。
  - 每工具沿用当前生产更严格值；若无现成策略则使用 10 s timeout、32 KiB result、maxCallsPerTurn=2。
  - 不删除 allowlist、不使用 wildcard。

- [ ] **Step 2: Qwen cold-start gate**
  - restart 后 `wait-ha-mcp` 必须发现全部 required enabled tools 才启动 Gateway。
  - Qwen health 中 Gateway ready、Frontend MCP initialized/ok、homeassistant ready。
  - 模型目录出现五个 `mcp__homeassistant__...` 工具且无名称碰撞。

- [ ] **Step 3: 直接 Tool 读路径**
  - get_playback_context：与实时 `GET /api/state` 对照 current/previous/next/count/remaining。
  - search_music：核对 total/preview/group identity；完整 Queue/library 不出现在 result。

- [ ] **Step 4: 直接 Tool 普通写路径**
  - play_song：使用 Step 3 search 返回的真实 song_id。
  - play_collection：使用真实 artist/album source_id，分别至少验证一次 normal/scoped random 中之一。
  - 每个写 Tool 一次调用；失败不通过重复 tool call 猜结果。

- [ ] **Step 5: random-library 关键真测**
  - 先用 `play_collection` 建立一个有多个 pending 的 ARTIST 或 ALBUM Queue，并记录 next/pending。
  - 再调用 `random_library_play` 一次。
  - 对照真实 MPD-Server Queue：必须成为新 TRACK context，旧 scoped pending 不继续排在 next；不得出现整个 LIBRARY random collection materialization。

- [ ] **Step 6: bounded tool policy**
  - 条件式 read/write/read 流程在现有 maxCallsPerTurn policy 内可完成。
  - 不为了复杂条件提高到无界；若某条需求确实超过现有上限，记录 GAP，回合同层审查。

- [ ] **Step 7: 写 Qwen MCP 部署报告**
  - 记录 Qwen version/hash、真实 tools/list names、allowlist 非秘密配置、direct Tool 结果和 random-library Queue 证据。
  - 不记录 token/Authorization。

- [ ] **Step 8: Commit report**

```bash
git add docs/superpowers/reports/2026-11-29-mpd-server-qwen-mcp-deployment.md
git commit -m "docs(mpd-server): record qwen mcp deployment"
```

**Stop after this commit.**

---

## B10: Tivoo/Qwen 多轮真实验收与分支收口

**本批目标：** 在 B8 HA 部署和 B9 Qwen MCP 直接调用都已稳定后，验证最终用户语音路径和多轮语义；只做验收与必要的小修，不扩展新音乐能力。需要真人发言的用例单独标记 MANUAL，不得用合成音频结果冒充真人远场验收。

**Files:**
- Create: `docs/superpowers/reports/2026-11-29-mpd-server-ha-integration-acceptance.md`
- Modify only if evidence exposes a contract defect: owning files from B1～B6

**Automatable first:**
- HA direct service + MCP calls重跑。
- Qwen text fallback 注入现有测试/诊断入口，验证复杂多步 Tool 顺序，不依赖 S3 语音。
- Control Center 核对 music Tool call/result/timing 可正常显示且不因大型 result 膨胀。

**Manual voice matrix:**
1. “下一首” → local route；Qwen 无 turn/tool。
2. “上一首” → local route。
3. “暂停” → local route。
4. “继续播放” → local route。
5. “现在播放什么？” → Qwen + get_playback_context。
6. “下一首是什么？” → Qwen + get_playback_context。
7. “后面还剩几首？” → Qwen + get_playback_context。
8. “搜索晴天” → search，结果少时问句确认；第二轮“现场版” → play_song。
9. “搜索周杰伦的歌” → total + group；第二轮“随机吧” → ARTIST play_collection randomize，绝不能 random_library。
10. “随机播放” → random_library_play；在此前已有 scoped pending 时仍切成新 TRACK context。
11. “随机播放这张专辑” → ALBUM collection randomize。
12. “播放周杰伦全部歌曲” → ARTIST collection full play。
13. “下一首如果还是周杰伦就再跳一个” → get context → next → get context → 条件第二次 next；不得模型自己维护 Queue 镜像。

**Failure/non-regression matrix:**
- MPD-Server unavailable → 明确失败，不 fallback 6600。
- search total=0 → 不播放。
- artist/album group ambiguous → 询问确认，不猜 ID。
- stale target/conflict → bounded refresh/retry，不重复副作用。
- Guard、local STT、Qwen TTS、follow-up、display、Control Center 不出现新回归。
- Qwen 单 turn 工具调用不超过现有 policy；条件控制无法在上限内完成时明确收口，不无界 loop。

- [ ] **Step 1: 先跑自动验收**
  - B7 HA acceptance。
  - B9 已验证的 direct MCP Tool 路径重跑一次 smoke。
  - 现有 Qwen/Tivoo关键 regression。
  - Qwen text path 的音乐工具序列。

- [ ] **Step 2: 执行 manual voice matrix**
  - 每轮记录：STT 文本、route(local/Qwen)、Tool 名/参数、MPD-Server 最终 state/Queue、语音反馈。
  - 搜索/随机类必须对照真实 MPD-Server state，而不是只听 Qwen 回答。

- [ ] **Step 3: 故障注入**
  - 短时使 MPD-Server API unavailable；验证恢复。
  - 模拟 stale target 或外部切歌后 seek/resume。
  - 禁止通过故障测试操作其它真实家庭设备。

- [ ] **Step 4: 最终软件回归**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server -q
./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py \
  tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py \
  tests/homeassistant/custom_components/tivoo/test_assist_satellite.py \
  tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py \
  tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py -q
node --test deploy/nas/qwen/tests/wait-ha-mcp.test.mjs
```

- [ ] **Step 5: Contract static audit**
  - 无 `MPDClient`/6600 direct client。
  - 三种播放语义仍对应 songs/tracks/collections 三条不同路径。
  - LLM result 无完整 Queue/library/group song_ids。
  - local quick matcher 未扩大到“随机/搜索/条件控制”。

- [ ] **Step 6: 写最终验收报告**
  - 对合同门禁逐项 PASS/FAIL/GAP。
  - MANUAL 未执行项必须标 GAP，不得写 PASS。
  - 若存在非阻断问题，记录实际影响和后续问题驱动修复方向；不在 B10 擅自扩大功能。

- [ ] **Step 7: 最终 diff/worktree review**
  - `git status --short`
  - `git diff --check`
  - 确认无临时 token、NAS config backup、抓包、PCM、缓存文件进入 Git。

- [ ] **Step 8: Commit final acceptance**

```bash
git add docs/superpowers/reports/2026-11-29-mpd-server-ha-integration-acceptance.md
git commit -m "docs(mpd-server): record integration acceptance"
```

**Stop after this commit.**

---

## Contract Coverage Map

| 合同范围 | Owning Batch |
|---|---|
| MSHA-C01～C15 权威/禁止边界 | B1～B7 static audit；B8～B10 real proof |
| MSHA-C16～C30 Config/Client/状态同步/幂等 | B1、B2、B8 |
| MSHA-C31～C45 media_player/control_target/volume | B3、B8 |
| MSHA-C46～C63 search/play_song/play_collection | B4、B8 |
| MSHA-C64～C94 Assist Tools/context/random-library | B4、B5、B9 |
| MSHA-C95～C99 random/collection/AutoPlay | B4、B7、B9 |
| MSHA-C100～C107 Tivoo local/Qwen/multi-turn | B5、B6、B9、B10 |
| MSHA-C108～C118 errors/conflicts/retry | B1～B4、B7、B8、B10 |
| MSHA-C119～C125 performance/non-regression | B2、B5～B10 |

## Execution Summary

```text
B1  client + idempotency/error
 ↓
B2  config/runtime + state/realtime coordinator
 ↓
B3  media_player
 ↓
B4  search/play/collection/random helpers + HA services
 ↓
B5  Assist MCP LLM Tools
 ↓
B6  Tivoo local quick controls
 ↓
B7  mocked cross-layer acceptance
 ↓
B8  NAS HA deploy + real non-voice acceptance
 ↓
B9  Qwen MCP allowlist + direct Tool acceptance
 ↓
B10 real Tivoo/Qwen multi-turn acceptance + final audit
```

B1～B5 不碰 Tivoo 语音主链；B6 只增加一个有界快捷路由 seam；B8 之前不修改真实 NAS 运行环境；B8/B9 又分别隔离 HA 与 Qwen 的真实部署问题。这样每个 Batch 都有明确 owner、独立测试和单独回滚点，适合逐会话执行。
