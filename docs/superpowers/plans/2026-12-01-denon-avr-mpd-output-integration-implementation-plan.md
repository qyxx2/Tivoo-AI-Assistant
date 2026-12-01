# Denon AVR-X1200W 音乐输出接入与音量路由 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不修改 MPD-Server 后端、不中断现有 Tivoo local-first/Qwen 链路的前提下，将 Denon AVR-X1200W 接入显式音乐播放前置准备，并建立本地/Qwen 共用的确定性听音音量路由、显式停止音乐关闭输出链、错误语音和 Tivoo error 显示。

**Architecture:** MPD-Server 继续唯一拥有音乐业务；`mpd_server` HA integration 的 Denon Playback Guard 只负责显式播放前准备。Tivoo integration 的 Listening Volume Router 统一处理 absolute/relative-percent 音量；显式 stop 由本地与 Qwen 共用的确定性 helper 执行 MPD pause→按当前 Denon state 最多一次 turn_off，普通 pause 保持不关功放；错误反馈继续复用现有 TTS-only、Qwen tool failure 和 display state machine。

**Tech Stack:** Home Assistant custom integrations / Python asyncio / HA media_player services / HA Assist LLM Tools / Qwen Frontend MCP / pytest / Node test runner。

**Spec:**
- `docs/superpowers/specs/2026-11-30-denon-avr-mpd-output-integration-design.md`
- `docs/superpowers/specs/2026-12-01-denon-avr-mpd-output-integration-contract-matrix.md`

**Planning base:** `feature/denon-avr-integration@82af907`

## Global Constraints

- 不修改 MPD-Server 后端，不新增 MPD 6600 client，不直接调用 denonavr/Telnet/HTTP 私有协议。
- Denon 只经 HA 标准 `media_player` 服务控制；固定实体 `media_player.ke_ting_denon_avr_x1200w`、音乐输入 `CBL/SAT`、声场 `DIRECT`。
- 正常显式播放动作只读一次 Denon state；成功 service 后不做确认 readback；异常仅允许额外一次诊断 readback。
- AutoPlay 自然推进、普通 pause、seek、MPD hardware volume、Tivoo TTS/提示音不得触发 Playback Guard；B9.1 起仅明确 stop 意图允许在 pause 成功后关闭 Denon。
- Listening Volume relative 默认步进 5%，显式百分比保留 `amount_percent=1..100`；Denon 用一次当前 `volume_level` 计算并调用一次 `volume_set`，Tivoo 基于 last successful cache 调整。
- `unknown` / `unavailable` / missing 绝不当作 `off`；不得 fallback 到 Tivoo 或红外；receiver relative 无合法 `volume_level` 时不得猜值。
- Qwen 只提取语义，不编排 Denon state machine；Qwen frontend 暴露两个 listening-volume Tools + B9.1 `tivoo__StopListeningMusic`，并继续禁用三个 raw volume Tools。
- 失败语音不得包含 traceback、entity id、HTTP status、私有 URL/token 或原始 service exception。
- 不修改、不依赖 `feature/tivoo-autonomous-workflows`。
- 每批只实现本批 owning scope；发现核心接口与合同不一致时停止在当前批，不静默扩大方案。

## Review Focus

以下五类最容易在实现时被“看起来正常”掩盖，所属批次必须显式测试：

1. `turn_on` service 返回前实体已经变成 `on`：B1 必须证明 listener-first 不漏事件且所有终态都 cleanup。
2. 切 source 前旧 source 已是 `DIRECT`：B1/B3 必须仍在切到 `CBL/SAT` 后再调用一次 `select_sound_mode(DIRECT)`。
3. `tivoo.set_volume` 发送失败：B4 必须证明 last-volume cache 保持旧值/unknown，绝不先写 cache。
4. 无关 Qwen Tool 失败：B7 必须证明不会触发 Denon/音量 error display，也不会解析 result 文本猜错误类型。
5. 两个连续 next：B1/B2 必须证明 prepare 可串行，但两个 MPD next mutation 都会执行，不能被 lock 去重。

## Planned File Structure

### 新增

- `homeassistant/custom_components/mpd_server/receiver.py`：Denon 常量、结构化 ReceiverFailure、Playback Guard、开机 waiter 与 prepare lock。
- `homeassistant/custom_components/tivoo/local_volume.py`：volume matcher、Listening Volume Router、结构化 volume failure。
- `tests/homeassistant/custom_components/mpd_server/test_receiver.py`：Guard 单元测试。
- `tests/homeassistant/custom_components/tivoo/test_local_volume.py`：matcher、Router、cache 行为测试。
- `docs/superpowers/reports/2026-12-01-denon-avr-preflight.md`：B0 实机时序与参数冻结证据。
- `docs/superpowers/reports/2026-12-01-denon-avr-integration-acceptance.md`：B8/B9 软件与真实链路最终验收。

### 修改

- `homeassistant/custom_components/mpd_server/__init__.py`：每 entry runtime 创建并持有一个 Guard。
- `homeassistant/custom_components/mpd_server/media_player.py`：play/next/previous 接入 Guard。
- `homeassistant/custom_components/mpd_server/services.py`：play_song/play_collection/random_library guarded helper 与 Context 传播。
- `homeassistant/custom_components/mpd_server/llm.py`：复用 guarded helper；不新增 prepare Tool。
- `tests/homeassistant/custom_components/mpd_server/test_media_player.py`
- `tests/homeassistant/custom_components/mpd_server/test_mpd_services.py`
- `tests/homeassistant/custom_components/mpd_server/test_llm.py`
- `homeassistant/custom_components/tivoo/__init__.py`：初始化 runtime last-volume cache。
- `homeassistant/custom_components/tivoo/services.py`：`tivoo.set_volume` 成功边界更新 cache。
- `homeassistant/custom_components/tivoo/local_music.py`：把本地音乐快速路径失败收口成安全用户语义。
- `homeassistant/custom_components/tivoo/assist_satellite.py`：volume quick route、本地错误 TTS、Qwen 失败显示接线。
- `homeassistant/custom_components/tivoo/display_state.py`：增加高于 SPEAKING/TOOLUSE 的 session-level ERROR intent。
- `homeassistant/custom_components/tivoo/llm.py`：两个专用 listening-volume Tools。
- `tests/homeassistant/custom_components/tivoo/test_services.py`
- `tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py`
- `tests/homeassistant/custom_components/tivoo/test_assist_satellite.py`
- `tests/homeassistant/custom_components/tivoo/test_display_state.py`
- `tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py`
- `deploy/nas/qwen/README.md`：记录生产 tool surface/timeout 规则；不写 token。
- 生产 NAS `frontend-mcp.json`：仅 B9 部署时修改，不把密钥或生产文件复制进 Git。

---

# B0：X1200W / HA / MCP 实机预检与参数冻结

**本批目标：** 在写 Guard 前先把会影响实现参数的真实时序测出来；只冻结 timeout/等待预算，不重新设计架构。

**Files:**
- Create: `docs/superpowers/reports/2026-12-01-denon-avr-preflight.md`
- No product-code changes.

**Consumes:** DAVR-C129～C134；当前真实 HA Denon entity 和标准 media_player services。

**Produces:**
- `DENON_POWER_ON_TIMEOUT_SECONDS` 的冻结值。
- off→on→source→DIRECT 最慢正常路径上界，用于 B9 playback MCP timeout。
- 普通 receiver volume service 时序，用于 B9 volume Tool timeout。
- 一次 `volume_up/down` 的真实步进记录；不改变 native-step 设计。

- [ ] **Step 1: 记录测试前状态**
  - 记录 entity state/source/sound_mode/volume，确认目标是 AVR-X1200W。
  - 不记录 HA token、私有 URL 或其它 secret。

- [ ] **Step 2: 从 standby 验证 `media_player.turn_on`**
  - 至少执行 3 次可重复的 off→on。
  - 每次记录 service call 起点、`state_changed -> on` 时间、service blocking 返回时间。
  - 验证“listener 先注册”可以覆盖 entity 先于 service return 变 on 的情况。

- [ ] **Step 3: 验证刚 on 后立即 source/mode**
  - `select_source(CBL/SAT)` 后立即 `select_sound_mode(DIRECT)`。
  - 不插入固定 sleep；若真实失败才回合同层，不在计划里预埋 delay。

- [ ] **Step 4: 验证 Denon native relative volume**
  - 各调用一次 `volume_up` / `volume_down`，记录实体 volume_level 前后变化和听感。
  - 不据此改成百分比自算。

- [ ] **Step 5: 冻结参数**
  - power-on waiter timeout 取“实测正常上界 + 小幅固定余量”，不设极端长兜底。
  - 分别记录 playback MCP 与 volume MCP 所需预算，不共用一个过长 timeout。

- [ ] **Step 6: 写 preflight 报告并提交**

```bash
git add docs/superpowers/reports/2026-12-01-denon-avr-preflight.md
git commit -m "docs(denon): record avr preflight timing"
```

**Stop after this commit.** 若 turn_on/source/mode 核心接口真实不可用，停止后续 B1，不切换红外或模型编排方案。

---

# B1：Denon Playback Guard 核心

**本批目标：** 只实现独立、可单测的 Denon prepare state machine，不接任何 MPD mutation。

**Files:**
- Create: `homeassistant/custom_components/mpd_server/receiver.py`
- Create: `tests/homeassistant/custom_components/mpd_server/test_receiver.py`
- Modify: `homeassistant/custom_components/mpd_server/__init__.py`

**Interfaces:**

```python
class ReceiverFailure(HomeAssistantError):
    code: str
    user_message: str

class DenonPlaybackGuard:
    def __init__(
        self,
        hass: HomeAssistant,
        *,
        entity_id: str = DENON_ENTITY_ID,
        power_on_timeout: float,
    ) -> None: ...

    async def async_prepare(self, *, context: Context | None = None) -> None: ...
```

固定常量只在 `receiver.py` 定义：
- `DENON_ENTITY_ID = "media_player.ke_ting_denon_avr_x1200w"`
- `DENON_MUSIC_SOURCE = "CBL/SAT"`
- `DENON_MUSIC_SOUND_MODE = "DIRECT"`

稳定错误：
- `receiver_unavailable`
- `receiver_power_on_timeout`
- `receiver_source_failed`
- `receiver_sound_mode_failed`

**Consumes:** B0 timeout；DAVR-C022～C042、C125～C128。

**Produces:** 一个 runtime-owned、进程内 `asyncio.Lock` 串行 prepare 的 Guard；lock 在 `async_prepare` 返回/抛错时释放，不覆盖 MPD mutation。

- [ ] **Step 1: 写 ready/on/off/unavailable 的失败测试**
  - ready：一次 state read，零 service。
  - on + correct source + wrong mode：只 `select_sound_mode`。
  - on + wrong source：`select_source` 后无条件 `select_sound_mode`。
  - unavailable/unknown/missing：抛 `ReceiverFailure("receiver_unavailable", ...)`，零 service。

- [ ] **Step 2: 写 listener-first 与 cleanup 测试**
  - listener 在 `turn_on` 前已注册。
  - 模拟 `on` event 在 service return 前发生仍成功。
  - success / service exception / timeout / CancelledError 都调用 unsubscribe。
  - 无 sleep/poll loop、turn_on 仅一次。

- [ ] **Step 3: 写异常 readback 与 no-retry 测试**
  - turn_on/source/mode failure 或 timeout 最多额外一次 `hass.states.get`。
  - 诊断 readback 不触发第二次 service。
  - 原始 exception 不进入 `user_message`。

- [ ] **Step 4: 写并发测试**
  - 两个 `async_prepare` 并发时 prepare service 不重叠。
  - 第二个调用仍独立读取一次 state，不共享“上一次 ready”缓存。

- [ ] **Step 5: 实现 `receiver.py`**
  - 使用 HA state + 标准 service。
  - 使用 one-shot `state_changed` waiter；listener first。
  - 所有 service 传入原 `Context`。
  - source 发生切换后固定再设 DIRECT。

- [ ] **Step 6: 在 MPD runtime 创建 Guard**
  - `async_setup_entry` 创建一个 `DenonPlaybackGuard` 放入 `runtime["receiver_guard"]`。
  - 不增加后台 task/poller。

- [ ] **Step 7: 运行本批测试**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server/test_receiver.py -q
```

Expected: PASS。

- [ ] **Step 8: Commit**

```bash
git add homeassistant/custom_components/mpd_server/receiver.py   homeassistant/custom_components/mpd_server/__init__.py   tests/homeassistant/custom_components/mpd_server/test_receiver.py
git commit -m "feat(denon): add playback guard"
```

**Stop after this commit.**

---

# B2：标准 MPD media_player 显式播放入口接 Guard

**本批目标：** 让 Tivoo 现有 next/previous/继续播放本地快速路径自然进入同一个 Guard，同时证明 pause/seek/hardware volume 不受影响。

**Files:**
- Modify: `homeassistant/custom_components/mpd_server/media_player.py`
- Modify: `tests/homeassistant/custom_components/mpd_server/test_media_player.py`

**Interfaces:**
- `MPDServerMediaPlayer.__init__(..., receiver_guard: DenonPlaybackGuard, ...)`
- `async_media_play` / `async_media_next_track` / `async_media_previous_track` 调用 `await receiver_guard.async_prepare(context=self._context)`。

**Consumes:** B1 Guard。

**Produces:** standard HA play/next/previous 统一 guarded；pause/seek/set_volume 保持原行为。

- [ ] **Step 1: 写 `media_play` early-return 测试**
  - authoritative MPD 已 `PLAYING` 时仍先调用 Guard。
  - Guard 成功后不调用 `client.async_resume`。

- [ ] **Step 2: 写 next/previous 顺序测试**
  - Guard success 后各执行一次对应 MPD mutation。
  - Guard failure 时 mutation 0 次。
  - 两次连续 next 最终 `client.async_next` 调用 2 次。

- [ ] **Step 3: 写非触发路径测试**
  - pause、seek、hardware volume 不调用 Guard。

- [ ] **Step 4: 修改 entity wiring 与方法顺序**
  - `async_setup_entry` 从 runtime 传入 Guard。
  - `async_media_play` 的 Guard 位于当前 PLAYING early-return 前。
  - next/previous 为 prepare → mutation。

- [ ] **Step 5: 运行本批测试**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server/test_media_player.py -q
```

Expected: PASS。

- [ ] **Step 6: Commit**

```bash
git add homeassistant/custom_components/mpd_server/media_player.py   tests/homeassistant/custom_components/mpd_server/test_media_player.py
git commit -m "feat(denon): guard standard mpd playback"
```

**Stop after this commit.**

---

# B3：play_song / collection / random / MPD LLM Tool 共用 guarded mutation

**本批目标：** 收口所有显式 MPD mutation；保持 no-match preflight 在 Guard 之前，LLM Tool 不直接调用 client 绕过 Guard。

**Files:**
- Modify: `homeassistant/custom_components/mpd_server/services.py`
- Modify: `homeassistant/custom_components/mpd_server/llm.py`
- Modify: `tests/homeassistant/custom_components/mpd_server/test_mpd_services.py`
- Modify: `tests/homeassistant/custom_components/mpd_server/test_llm.py`

**Interfaces:**

```python
async def async_play_song(
    client: MPDServerClient,
    guard: DenonPlaybackGuard,
    song_id: str,
    *,
    context: Context | None = None,
) -> dict[str, Any]: ...

async def async_play_collection(
    client: MPDServerClient,
    guard: DenonPlaybackGuard,
    source_type: str,
    *,
    source_id: str | None = None,
    query: str | None = None,
    randomize: bool = False,
    context: Context | None = None,
) -> dict[str, Any]: ...

async def async_random_library_play(
    client: MPDServerClient,
    guard: DenonPlaybackGuard,
    *,
    chooser: Callable[[Sequence[str]], str] | None = None,
    context: Context | None = None,
) -> dict[str, Any]: ...
```

**Consumes:** B1 Guard；现有 MPD service helper/LLM Tool 业务语义。

**Produces:** HA services 与 MPD LLM Tools 使用完全相同的 guarded helper。

- [ ] **Step 1: 写 play_song 顺序测试**
  - 空 song_id 在 Guard 前 ValueError。
  - 有效 song_id：Guard success → `client.async_play_song`。
  - Guard failure → client mutation 0 次。

- [ ] **Step 2: 写 collection preflight 测试**
  - normalize/build_collection 先执行。
  - no_match 返回且 Guard 0 次。
  - 有成员时 Guard → `async_play_collection`。
  - source 切换逻辑只属于 Guard，不复制到 services。

- [ ] **Step 3: 写 random-library preflight 测试**
  - list/filter/choose AVAILABLE candidate 先执行。
  - 无 candidate 时 Guard 0 次。
  - 有 candidate 时 Guard → `async_start_track`。
  - 保持“全库随机只选一首起播”的既有语义。

- [ ] **Step 4: 修改 HA service handlers**
  - 从唯一 runtime 同时取得 `client` 和 `receiver_guard`。
  - 把 `call.context` 传入 helper/Guard。

- [ ] **Step 5: 修改 MPD LLM Tools**
  - PlaySong/PlayCollection/RandomLibraryPlay 取得同一 runtime Guard。
  - 传入 `llm_context.context`。
  - 不新增 `prepare_receiver` Tool，不让 Qwen读取状态后自行编排。

- [ ] **Step 6: 写 LLM Tool 复用测试**
  - Tool 调 guarded helper，不直接 client。
  - ReceiverFailure 转成安全 `HomeAssistantError`，保留 `code: user_message`，不暴露 diagnostic。
  - MPD 原 Tool 名与 payload 语义不变。

- [ ] **Step 7: 运行本批测试**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/mpd_server/test_mpd_services.py   tests/homeassistant/custom_components/mpd_server/test_llm.py -q
```

Expected: PASS。

- [ ] **Step 8: Commit**

```bash
git add homeassistant/custom_components/mpd_server/services.py   homeassistant/custom_components/mpd_server/llm.py   tests/homeassistant/custom_components/mpd_server/test_mpd_services.py   tests/homeassistant/custom_components/mpd_server/test_llm.py
git commit -m "feat(denon): guard mpd service mutations"
```

**Stop after this commit.**

---

# B4：Listening Volume Router 与 Tivoo last-successful cache

**本批目标：** 先建立唯一音量设备选择器和可靠 cache，不接自然语言 matcher/Qwen Tool。

**Files:**
- Create: `homeassistant/custom_components/tivoo/local_volume.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_local_volume.py`
- Modify: `homeassistant/custom_components/tivoo/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/services.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_services.py`

**Interfaces:**

```python
VolumeTarget = Literal["auto", "receiver", "tivoo"]
VolumeDirection = Literal["up", "down"]

class ListeningVolumeFailure(HomeAssistantError):
    code: str
    user_message: str

async def async_adjust_listening_volume(
    hass: HomeAssistant,
    runtime: dict,
    *,
    direction: VolumeDirection,
    target: VolumeTarget,
    context: Context | None = None,
) -> dict[str, Any]: ...

async def async_set_listening_volume(
    hass: HomeAssistant,
    runtime: dict,
    *,
    volume: int,
    target: VolumeTarget,
    context: Context | None = None,
) -> dict[str, Any]: ...
```

成功结果至少返回 `{"status": "accepted", "target": "receiver"|"tivoo"}`。

稳定错误：
- `receiver_unavailable`
- `receiver_off`
- `tivoo_volume_unknown`

**Consumes:** DAVR-C056～C074、C100～C101。

**Produces:** 本地与 Qwen 后续都可直接调用的 Router。

- [ ] **Step 1: 写 `tivoo.set_volume` cache 测试**
  - runtime 初始化 `last_tivoo_volume_percent = None`。
  - service 成功后写入 exact 0..100。
  - command adapter 抛错时 cache 不变。
  - Control Center/直接 HA service 使用同一 handler，因此同样更新 cache。

- [ ] **Step 2: 把 set_volume 从 generic simple handler 拆成专用 handler**
  - 仍发送同一个 `TivooCommand(name="set_volume", ...)`。
  - 仅在 `await command_adapter.async_execute` 成功后更新 cache。
  - 其它 simple services 不动。

- [ ] **Step 3: 写 auto target 测试**
  - Denon on → receiver。
  - off → Tivoo。
  - unavailable/unknown/missing → `receiver_unavailable`。
  - 每条 auto 命令只读取一次 Denon state。

- [ ] **Step 4: 写 explicit target 测试**
  - receiver on 执行；off → `receiver_off`，不 turn_on。
  - target=tivoo 完全不读取 Denon。

- [ ] **Step 5: 写 Denon volume 测试**
  - relative up/down 只调用 `media_player.volume_up/down`。
  - absolute 40 → `media_player.volume_set(volume_level=0.40)`。
  - service error 不 fallback Tivoo。

- [ ] **Step 6: 写 Tivoo relative/absolute 测试**
  - relative = cache ± 5，clamp 0..100，再调用 `tivoo.set_volume`。
  - cache unknown relative → `tivoo_volume_unknown`。
  - absolute 成功后由 service handler建立新 cache 基线。

- [ ] **Step 7: 实现 Router**
  - 只用 HA 标准 media_player service + 现有 `tivoo.set_volume`。
  - 不建立第二套 Tivoo command path，不新增硬件 volume readback。

- [ ] **Step 8: 运行本批测试**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_local_volume.py   tests/homeassistant/custom_components/tivoo/test_services.py -q
```

Expected: PASS。

- [ ] **Step 9: Commit**

```bash
git add homeassistant/custom_components/tivoo/local_volume.py   homeassistant/custom_components/tivoo/__init__.py   homeassistant/custom_components/tivoo/services.py   tests/homeassistant/custom_components/tivoo/test_local_volume.py   tests/homeassistant/custom_components/tivoo/test_services.py
git commit -m "feat(tivoo): add listening volume router"
```

**Stop after this commit.**

---

# B5：本地 volume quick route 与安全失败语音入口

**本批目标：** 只把高确定性短句接入 B4 Router，并让本地业务失败可以携带安全 user_message；复杂表达仍进入 Qwen。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/local_volume.py`
- Modify: `homeassistant/custom_components/tivoo/local_music.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_local_volume.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_assist_satellite.py`

**Interfaces:**

```python
@dataclass(frozen=True, slots=True)
class VolumeCommand:
    operation: Literal["relative_up", "relative_down", "absolute"]
    target: VolumeTarget
    value: int | None = None

def match_listening_volume_command(text: str) -> VolumeCommand | None: ...

async def async_handle_listening_volume_command(
    hass: HomeAssistant,
    runtime: dict,
    text: str,
    *,
    context: Context,
) -> dict[str, Any] | None: ...
```

`local_music.py` 的 quick result 改成能表达：
- handled/success
- handled/error + safe user_message
- unhandled

未知 MPD/HA exception 统一映射为“播放失败，请稍后再试”；已知 receiver code 使用合同里的短语音，不朗读原异常。

**Consumes:** B2 standard entity Guard、B4 Router；DAVR-C075～C081、C104～C107。

**Produces:** 路由顺序 `music quick → volume quick → sentence triggers → HA local intents → Qwen`。

- [ ] **Step 1: 写 matcher 表格测试**
  - generic up/down、receiver explicit、Tivoo explicit、absolute 0..100。
  - 仅规范空白、末尾标点、百分号。
  - 复杂/含糊表达返回 None。
  - music matcher 与 volume matcher 无重叠。

- [ ] **Step 2: 写 route 顺序测试**
  - music hit 时不运行 volume matcher。
  - volume hit 时不进入 sentence/local intent/Qwen。
  - volume miss 保持现有 fallback。

- [ ] **Step 3: 写本地 volume success/failure 测试**
  - success 使用现有 local success ACK。
  - `ListeningVolumeFailure.user_message` 走 `_async_run_local_tts`，不只播 generic failure ACK。
  - action 只执行一次。

- [ ] **Step 4: 收口 local_music failure**
  - known receiver failure code → 对应安全短语音。
  - 其它 HomeAssistantError → generic playback failure。
  - 不把 `str(raw_exception)` 直接 TTS。

- [ ] **Step 5: 调整 LocalRouteResult 消费顺序**
  - `response_type=="error" and speech`：先标记真实失败，再走 TTS-only。
  - 没有安全 speech 的旧 error 仍可使用现有 failure ACK，避免无关路径行为突变。

- [ ] **Step 6: 运行本批测试**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_local_volume.py   tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py -q
```

Expected: PASS。

- [ ] **Step 7: Commit**

```bash
git add homeassistant/custom_components/tivoo/local_volume.py   homeassistant/custom_components/tivoo/local_music.py   homeassistant/custom_components/tivoo/assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_local_volume.py   tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py
git commit -m "feat(tivoo): route local listening volume"
```

**Stop after this commit.**

---

# B6：Assist MCP 专用 Listening Volume Tools

**本批目标：** 新增两个语义窄、结果稳定的 Tool；HA 内 raw Tivoo/MediaPlayer 能力仍保留，生产 Qwen surface 到 B9 才切换。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/llm.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py`
- Modify: `deploy/nas/qwen/README.md`

**Interfaces:**
- Tool raw name: `tivoo__AdjustListeningVolume`
  - args: `direction = up|down`, `target = auto|receiver|tivoo`
- Tool raw name: `tivoo__SetListeningVolume`
  - args: `volume = int 0..100`, `target = auto|receiver|tivoo`

两个 Tool 都调用 B4 Router；`target=auto` 时 Qwen 不预查功放。

**Consumes:** B4 Router；DAVR-C082～C094、C108～C112。

**Produces:** HA Assist MCP 可发现两个专用 Tool；原 `tivoo__SetVolume` 与通用 media_player Tools 仍存在于 HA，只等待 B9 frontend policy 禁用。

- [ ] **Step 1: 写 Tool schema/name 测试**
  - exact raw names。
  - direction/target/volume schema 严格拒绝越界值和多余字段。

- [ ] **Step 2: 写 Router delegation 测试**
  - Tool 只传 operation/target/value/context。
  - auto 不调用 GetLiveContext，不在 Tool 内判断 Denon。

- [ ] **Step 3: 写 safe failure 测试**
  - `ListeningVolumeFailure` 转为 `HomeAssistantError("code: user_message")`。
  - diagnostic/raw exception 不出现在 Tool error 文本。
  - 同一 Tool call 只执行一个 Router action。

- [ ] **Step 4: 注册两个 Tool**
  - 不删除 `tivoo__SetVolume` 的 HA Tool 注册。
  - 不新增 `prepare_receiver` / Denon service Tool。

- [ ] **Step 5: 更新 Qwen README policy**
  - 记录生产 frontend 应 enable 两个新 Tool。
  - 记录应 disable `media_player__HassSetVolume`、`media_player__HassSetVolumeRelative`、`tivoo__SetVolume`。
  - 强调这是 frontend surface 缩窄，不删除底层 HA 能力。

- [ ] **Step 6: 运行本批测试**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py -q
```

Expected: PASS。

- [ ] **Step 7: Commit**

```bash
git add homeassistant/custom_components/tivoo/llm.py   tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py   deploy/nas/qwen/README.md
git commit -m "feat(tivoo): add listening volume tools"
```

**Stop after this commit.**

---

# B7：错误显示优先级与 Qwen failure 接线

**本批目标：** 复用现有 `error` 16×16 preset，把真实本地失败/Qwen相关 Tool 失败转成会话级可见反馈；不解析模型回复或 MCP result 文本。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/display_state.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_display_state.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_assist_satellite.py`

**Interfaces / planner call:**
- 新增 `DisplayState.ERROR`，声明顺序高于 `SPEAKING` 和 `TOOLUSE`。
- 复用 `build_expression_command("error")`。
- fallback visible TTL 固定 `FAILURE_DISPLAY_TTL_SECONDS = 3.0`；仅用于失败语音自身不可播放/无终态可清除时，不延长正常 turn。
- Qwen relevant failed Tool 只按 exact/suffix tool name 集合判断，不看 `event["result"]` 文本：
  - MPD play_song / play_collection / random_library_play
  - `tivoo__AdjustListeningVolume`
  - `tivoo__SetListeningVolume`

**Consumes:** B5 local safe failures、B6 Qwen Tools；DAVR-C113～C119、C141～C145。

**Produces:** error 显示不会被普通 speaking/tooluse 立即覆盖，正常 TTS/PCM terminal 后释放。

- [ ] **Step 1: 写 DisplayState precedence 测试**
  - ERROR 与 SPEAKING/TOOLUSE 同时存在时 ERROR 胜出。
  - end_generation 清理 ERROR。
  - 3 s TTL 到期可回落，不制造新的全局 timer/poller。

- [ ] **Step 2: 写本地失败显示测试**
  - volume/音乐 structured failure 在启动错误 TTS 前 clear TOOLUSE/THINKING 并设置 ERROR。
  - 成功 quick route 不设置 ERROR。
  - TTS failure 时 ERROR 至少保留 TTL。

- [ ] **Step 3: 写 Qwen tool.call failed 测试**
  - relevant Tool `status=failed` → clear TOOLUSE/THINKING 并设置 ERROR。
  - received/running/completed 不触发 ERROR。
  - 无关 Tool failed 不触发 ERROR。
  - 修改 `result` 文本不影响判断，证明没有文本解析。

- [ ] **Step 4: 保持 Qwen failure 语音现有行为**
  - 不拦截普通 MCP failure；Gateway 仍可把 safe Tool failure 返回模型并生成最终音频。
  - 不新增第二次 TTS、不自动 retry、不声称恢复成功。

- [ ] **Step 5: 运行本批测试**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_display_state.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_qwen_realtime.py -q
```

Expected: PASS。

- [ ] **Step 6: Commit**

```bash
git add homeassistant/custom_components/tivoo/display_state.py   homeassistant/custom_components/tivoo/assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_display_state.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py
git commit -m "feat(tivoo): show receiver failure state"
```

**Stop after this commit.**

---

# B8：软件合同验收与静态边界审计

**本批目标：** 在任何生产部署前，证明设计/合同已经在 mock HA 环境闭环；本批只允许修复暴露出的本分支缺陷，不扩展功能。

**Files:**
- Create/Update: `docs/superpowers/reports/2026-12-01-denon-avr-integration-acceptance.md`
- Modify product code only if a B1～B7 owning defect is exposed.

**Consumes:** B1～B7。

**Produces:** 软件侧合同门禁逐项 PASS/FAIL/GAP；只有 PASS 才进入 B9。

- [ ] **Step 1: 跑 mpd_server 全专项**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server -q
```

Expected: PASS。

- [ ] **Step 2: 跑 Tivoo 相关专项**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_local_volume.py   tests/homeassistant/custom_components/tivoo/test_services.py   tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py   tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_display_state.py   tests/homeassistant/custom_components/tivoo/test_qwen_realtime.py   tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py   tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py -q
```

Expected: PASS。

- [ ] **Step 3: 跑 Qwen frontend cold-start 回归**

```bash
node --test deploy/nas/qwen/tests/wait-ha-mcp.test.mjs
```

Expected: PASS。

- [ ] **Step 4: Contract static audit**
  - 无 direct denonavr/Telnet/HTTP receiver control。
  - 无新 MPD 6600 client。
  - 无 receiver poll loop / 无 AutoPlay hook。
  - `pause/seek/hardware volume` 无 Guard。
  - Qwen 没有 prepare_receiver Tool / Denon state machine 编排。
  - `feature/tivoo-autonomous-workflows` 内容未被合入或依赖。

- [ ] **Step 5: Context/Control Center mock audit**
  - Denon service 与同一用户动作的 MPD/volume service 保持原 `Context`。
  - Control Center 继续从真实 service/tool events 记录，不新增自然语言解析事实。

- [ ] **Step 6: Review Focus 五项逐条核销**
  - listener race。
  - source-old-mode DIRECT。
  - set_volume failure cache。
  - unrelated Qwen Tool failed。
  - two-next no dedupe。

- [ ] **Step 7: 写软件验收报告**
  - 按合同门禁 AUTHORITY、READY-NOOP、SOURCE-MODE、POWER-ON、GUARD-COVERAGE、VOLUME-*、MCP-*、ERROR-*、CONTEXT、CONCURRENCY、NON-REGRESSION 逐项记录。
  - 真实硬件/Qwen frontend 尚未部署的项标“B9 pending”，不得提前 PASS。

- [ ] **Step 8: Commit**

```bash
git add docs/superpowers/reports/2026-12-01-denon-avr-integration-acceptance.md
git commit -m "test(denon): record software acceptance"
```

**Stop after this commit.**

---

# B9：NAS/HA/Qwen 真实部署与最终验收

**本批目标：** B8 全部软件门禁通过后，才部署到真实 HA/Qwen；验证 X1200W、真实 tool catalog、frontend policy、语音与显示，完成最终收口。

**Files:**
- Update: `docs/superpowers/reports/2026-12-01-denon-avr-integration-acceptance.md`
- Production NAS Qwen `frontend-mcp.json`: runtime-only change, do not add secrets to Git.

**Consumes:** B0 参数、B8 software PASS；DAVR-C122～C136 与全部 HARD ACCEPTANCE。

**Produces:** 真实部署 evidence + 最终 PASS/FAIL/GAP。

- [ ] **Step 1: 部署 HA custom components**
  - 只部署本分支所需 mpd_server/tivoo 文件。
  - 重启/重载后确认两个 integration 正常加载，Denon entity 可读。
  - 不触碰 `feature/tivoo-autonomous-workflows` 部署内容。

- [ ] **Step 2: 验证真实 Guard 基础场景**
  - ready：零 Denon service + 一次 MPD mutation。
  - on/source correct/mode wrong：只设 DIRECT。
  - on/wrong source：source → DIRECT。
  - off：listener-first 语义按 B0 timeout 成功。
  - unavailable：阻断 MPD mutation。
  - collection no_match/random no candidate 不开功放。
  - media_play 在 MPD 已 PLAYING 时仍准备 Denon。

- [ ] **Step 3: 验证真实音量 Router**
  - generic + Denon on → native receiver step。
  - generic + Denon off → Tivoo cache ±5。
  - explicit receiver off → receiver_off，不开机。
  - explicit Tivoo → 不读取 Denon。
  - HA reload 后 Tivoo cache unknown relative → 明确失败；absolute 可重新建立基线。

- [ ] **Step 4: 读取真实 Assist MCP `tools/list`**
  - 确认两个新 raw Tool exact name。
  - 确认三个 raw volume Tool 仍存在于 HA 底层。
  - 检查名称碰撞。

- [ ] **Step 5: 更新生产 Qwen frontend surface**
  - enable `tivoo__AdjustListeningVolume` / `tivoo__SetListeningVolume`。
  - disable `media_player__HassSetVolume` / `media_player__HassSetVolumeRelative` / `tivoo__SetVolume`。
  - `mpd_server__play_song` / `play_collection` / `random_library_play` 以及 `media_player__HassMediaNext` / `HassMediaPrevious` / `HassMediaUnpause` 的 timeout 使用 B0 off→ready 最慢正常预算的有限上界。
  - 两个 listening-volume Tools timeout 使用 B0 普通 service 预算，不盲目跟随 playback timeout。
  - `maxResultBytes` / `maxCallsPerTurn` 保持现有有界 policy。

- [ ] **Step 6: 重启 Qwen 并验证 cold-start gate**
  - wait-ha-mcp 必须看到所有 enabled Tools 才启动 Gateway。
  - 模型目录只暴露 frontend enabled surface。
  - 证明三个 raw volume Tools 对 Qwen disabled，但 HA Dashboard/Control Center 仍可用底层 service。

- [ ] **Step 7: 直接 Tool 真实验收**
  - AdjustListeningVolume auto/receiver/tivoo 各至少一例。
  - SetListeningVolume receiver/tivoo 各至少一例。
  - receiver unavailable/off 与 Tivoo cache unknown 验证 safe tool error。
  - 单次用户音量动作只调用一个 listening-volume Tool。

- [ ] **Step 8: 本地语音真实验收**
  - 下一首 / 上一首 / 继续播放走 local music route + Guard。
  - “音量调小一点”在 Denon on/off 两种状态验证不同目标。
  - “功放音量…” / “Tivoo 音量…”验证 explicit target。
  - 失败时播合同短语音，不只 generic failure ACK。

- [ ] **Step 9: Qwen 语音真实验收**
  - 复杂音量表达只调用专用 Tool。
  - MPD play_song/play_collection/random_library Tool 经 Guard。
  - 对 `media_player.mpd_server` 的 HassMediaNext/Previous/Unpause 各做至少一次 direct Tool smoke，确认仍经实体 Guard。
  - Tool failure 后 Qwen 最终语音忠实表达安全错误，不编造 retry/recovery。
  - Qwen 不出现 GetLiveContext→Denon services→MPD 的模型侧编排。

- [ ] **Step 10: error 显示真实验收**
  - 本地 receiver failure、Qwen relevant Tool failure 都显示现有 `error`。
  - ERROR 不被 TOOLUSE/SPEAKING 立即盖掉。
  - 正常语音终态后释放。
  - 失败语音自身失败时保留约 3 s 可见 error 后回落。

- [ ] **Step 11: AutoPlay / non-regression**
  - 让 MPD-Server 自然推进一首，确认无新增 Denon check/service。
  - MPD hardware volume 仍独立。
  - Tivoo TTS/提示音、follow-up、Target Speaker Guard、Control Center 无新回归。

- [ ] **Step 12: 最终合同核销**
  - C129～C136 全部改为真实 evidence。
  - 所有 HARD ACCEPTANCE / HARD PERFORMANCE / NON-REGRESSION 门禁逐项 PASS/FAIL/GAP。
  - MANUAL 未执行项只能记 GAP。

- [ ] **Step 13: 最终 diff/worktree 检查**

```bash
git status --short
git diff --check
git diff main...HEAD --stat
```

确认无 token、NAS 持久配置备份、抓包、PCM、缓存文件进入 Git。

- [ ] **Step 14: Commit final acceptance**

```bash
git add docs/superpowers/reports/2026-12-01-denon-avr-integration-acceptance.md
git commit -m "docs(denon): record final integration acceptance"
```

**Stop after this commit.**

---

# B9.1：停止音乐语义与百分比音量修正

**B9.1 execution base:** `feature/denon-avr-integration@c0303ce`。B0～B9 已完成；新窗口只执行 B9.1，不重跑旧批次、不重新做 B0/B9 功放 preflight。

**本批目标：** 修正 B9 真实使用暴露的三个同一控制边界问题：明确“暂停”与“停止音乐”语义；将普通听音相对音量改为默认 ±5%、支持显式百分比幅度；消除旧 `TivooSetVolume` 无设备限定句式绕过 Listening Volume Router 的冲突。

**根因证据（2026-12-01）：**
- Control Center 两次“停止播放音乐”均由 Qwen 调用 `media_player__HassMediaPause`，没有 Denon `turn_off`；这符合旧 DAVR-C008/C018，而不符合本批新需求。
- B0 实测 Denon native `volume_up/down` 单步仅为 HA `volume_level ±0.005`；旧 DAVR-C063/C064 明确要求 native step，因此“调大一点”过小是旧策略本身。
- “音量调大百分之五”真实调用 `tivoo__AdjustListeningVolume`，但 Tool 只有 `direction/target`，百分比幅度被丢失。
- “音量调到五十”真实被 HA 旧 `TivooSetVolume` sentence intent 抢先处理并调用 `tivoo.set_volume(50)`；新 Router 没有参与。
- 真实 Assist MCP 没有标准 `HassMediaStop` Tool，因此不能只增加 `media_player.media_stop` 后期待 Qwen 自动获得可靠 stop 入口。

## B9.1 Contract Overrides

B9.1 执行前先修订设计/合同；以下语义覆盖 B0～B9 中冲突的旧条款：

- **显式 stop 是唯一自动关功放例外。** “暂停/暂停播放”仍只 pause；“停止播放音乐/停止音乐/停止播放/别放了/别播了”等明确 stop 意图执行 MPD pause 后关闭 Denon。播放失败、队列结束、会话结束、AutoPlay、普通 pause 仍不得自动关功放。
- **stop 不清 Queue、不改变 AutoPlay 定义。** 只复用现有 MPD pause，再根据 Denon 当前 HA state 最多调用一次 `media_player.turn_off`；不 retry、不 rollback、不 source/mode 操作。
- **stop 时 Denon 已 off 不再发 turn_off；unknown/unavailable/missing 不盲目关机。** MPD pause 成功后返回安全 receiver failure；不得为了 stop 先 turn_on。
- **普通相对听音音量默认步进改为 5%。** 不再使用单次 Denon native `volume_up/down` 作为 Listening Volume Router 的相对实现。
- **显式相对百分比必须保留幅度。** `amount_percent=1..100`；用户未说幅度时默认 5。Denon 使用当前 HA `volume_level +/- amount/100`，clamp 到 `0.0..1.0` 后一次 `volume_set`；Tivoo 使用 last-successful cache +/- amount 后一次 `tivoo.set_volume`。
- **Denon 相对调整只允许一次 receiver state read。** 目标选择和当前 `volume_level` 共用同一个 `State` 对象；成功后不额外 readback。
- **Denon state=on 但 `volume_level` 缺失/非法时不猜值。** 返回稳定 `receiver_volume_unknown`，不得 fallback Tivoo。
- **通用音量句式不得直接进入 `TivooSetVolume`。** 旧 custom sentence 只保留明确点名 Tivoo/本体/小电视等设备的规则；“音量调到五十”“把音量调到50%”等未点名设备的复杂表达未被 strict matcher 命中时进入 Qwen，再由专用 Listening Volume Tool + Router 决定目标。
- **Qwen 新增专用 stop Tool。** 不要求模型自行编排 `HassMediaPause + Denon turn_off`。
- **实机测试功放限制：** 禁止无意义重复开关；任何滚动 60 秒内最多 2 次 power transition，且不得连续快速切换。能靠软件/只读证据验收的项目不得触碰功放。

## B9.1 Review Focus

1. “暂停播放”绝不能因为新增 stop 逻辑而关 Denon；“停止播放音乐”才是 pause→off。
2. stop 时 Denon 已 off：只 pause，不 turn_on、不重复 turn_off；pause 失败时不继续关功放。
3. receiver relative 默认 5%、显式 10% 必须分别形成一次 `volume_set(current±0.05/0.10)`，不能循环调用 native step。
4. receiver `volume_level` 缺失/非法时必须安全失败，不能从 0/50% 猜基线。
5. `TivooSetVolume` custom sentence 中所有剩余规则必须显式包含 Tivoo 设备限定；通用“音量调到五十/把音量调到50%”不得再直接调用 `tivoo.set_volume`。

---

### Task B9.1-1：修订设计与合同，冻结新语义

**Files:**
- Modify: `docs/superpowers/specs/2026-11-30-denon-avr-mpd-output-integration-design.md`
- Modify: `docs/superpowers/specs/2026-12-01-denon-avr-mpd-output-integration-contract-matrix.md`

**Interfaces:**
- Consumes: B9.1 Contract Overrides。
- Produces: 后续代码任务唯一权威语义；旧 DAVR-C008/C063/C064/C070/C078/C082 的冲突内容被明确替换，并新增 stop/route-deconflict 合同。

- [ ] **Step 1: 修订 stop 合同**
  - DAVR-C008 改为“除显式 stop 外不自动关功放”。
  - DAVR-C018 保持“普通 pause 不触发 Guard/不关功放”。
  - 新增 stop 合同：pause 成功后读 Denon state；on→一次 `turn_off`，off→no-op，untrusted→safe failure；无 turn_on/retry/queue clear。

- [ ] **Step 2: 修订相对音量合同**
  - DAVR-C063/C064 改为 receiver relative 使用当前 `volume_level` + `amount_percent` 后一次 `volume_set`。
  - DAVR-C070 改为 Tivoo cache +/- `amount_percent`，默认 5。
  - DAVR-C078 允许 relative 携带 optional amount。
  - DAVR-C082 改为 `AdjustListeningVolume(direction,target,amount_percent=5)`。

- [ ] **Step 3: 补充 routing/tool 合同**
  - 明确无设备限定 `TivooSetVolume` sentence 禁止。
  - 明确新增 `tivoo__StopListeningMusic`，只用于 explicit stop，不替代 pause。
  - 新增 `receiver_volume_unknown -> 功放当前音量无法读取` 和 `receiver_power_off_failed -> 功放关闭失败` 安全错误语义。

- [ ] **Step 4: 自检合同无残留冲突**

Run:
```bash
grep -n -E "不自动关功放|native relative|原生步进|volume_up|volume_down|TivooSetVolume|StopListeningMusic|amount_percent" \
  docs/superpowers/specs/2026-11-30-denon-avr-mpd-output-integration-design.md \
  docs/superpowers/specs/2026-12-01-denon-avr-mpd-output-integration-contract-matrix.md
git diff --check
```

Expected: 不再存在“所有 stop 都禁止 turn_off”或“Listening Volume receiver relative 必须 native step”的有效冲突条款。

- [ ] **Step 5: Commit**

```bash
git add docs/superpowers/specs/2026-11-30-denon-avr-mpd-output-integration-design.md \
        docs/superpowers/specs/2026-12-01-denon-avr-mpd-output-integration-contract-matrix.md
git commit -m "docs(denon): revise stop and volume semantics"
```

---

### Task B9.1-2：实现共享“停止音乐”动作，本地与 Qwen 共用

**Files:**
- Modify: `homeassistant/custom_components/tivoo/local_music.py`
- Modify: `homeassistant/custom_components/tivoo/llm.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_assist_satellite.py`

**Interfaces:**
- Produces:
  - `async_stop_listening_music(hass: HomeAssistant, *, context: Context) -> dict[str, Any]`
  - Qwen Tool exact raw name: `tivoo__StopListeningMusic`
  - no-arg Tool；成功返回 bounded `{status:"accepted", receiver:"off"|"already_off"}`。
- Consumes: existing MPD media_player entity lookup、`media_player.media_pause`、`DENON_ENTITY_ID`、HA `media_player.turn_off`、`ReceiverFailure`。

- [ ] **Step 1: 写 stop matcher / pause distinction 的 failing tests**
  - `停止播放音乐`、`停止音乐`、`停止播放`、`别放了`、`别播了` → `stop`。
  - `暂停`、`暂停播放` → `pause`。
  - “停一下”不做模糊 stop，继续 fallback。

- [ ] **Step 2: 写共享 stop helper 的 failing tests**
  - Denon on：同一 Context 下顺序严格为 `media_pause(MPD)` → `turn_off(Denon)`，各一次。
  - Denon off：只 `media_pause`，零 `turn_off`、零 `turn_on`。
  - pause service 失败：不执行任何 Denon power service。
  - Denon unknown/unavailable/missing：pause 成功后返回 `receiver_unavailable`，不盲目 `turn_off`。
  - Denon `turn_off` service 失败：映射 `receiver_power_off_failed: 功放关闭失败`，不 retry。

- [ ] **Step 3: 实现 `async_stop_listening_music(...)` 与本地 stop 分支**
  - 不新增 MPD client，不清 queue。
  - 普通 pause 仍走原 `media_player.media_pause` 分支。
  - stop 不经过 Playback Guard，不 source/mode read/write。

- [ ] **Step 4: 写 `tivoo__StopListeningMusic` Tool failing tests**
  - schema 无参数。
  - 调用一次共享 helper，传播原 `Context`。
  - `ReceiverFailure` 仅暴露稳定 code + user_message。
  - description 明确：stop/end music 使用本 Tool；temporary pause 不使用。

- [ ] **Step 5: 注册 Tool 并纳入 Qwen failure-display identity**
  - `tivoo/llm.py` 注册 `StopListeningMusicTool`。
  - `assist_satellite.py` 的 `_QWEN_FAILURE_DISPLAY_TOOLS` 增加 `tivoo__StopListeningMusic`。

- [ ] **Step 6: 定向 GREEN**

Run:
```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py \
  tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py \
  tests/homeassistant/custom_components/tivoo/test_assist_satellite.py -q
```

Expected: all pass；pause tests明确证明无 Denon off。

- [ ] **Step 7: Commit**

```bash
git add homeassistant/custom_components/tivoo/local_music.py \
        homeassistant/custom_components/tivoo/llm.py \
        homeassistant/custom_components/tivoo/assist_satellite.py \
        tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py \
        tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py \
        tests/homeassistant/custom_components/tivoo/test_assist_satellite.py
git commit -m "fix(tivoo): distinguish stop music from pause"
```

---

### Task B9.1-3：Listening Volume 支持默认 5% 与显式百分比幅度

**Files:**
- Modify: `homeassistant/custom_components/tivoo/local_volume.py`
- Modify: `homeassistant/custom_components/tivoo/llm.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_local_volume.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py`

**Interfaces:**
- Change:
  - `async_adjust_listening_volume(..., direction: VolumeDirection, target: VolumeTarget, amount_percent: int = 5, context: Context | None = None) -> dict[str, Any]`
  - `tivoo__AdjustListeningVolume` adds optional integer `amount_percent`, range `1..100`, default `5`。
- Preserve:
  - `async_set_listening_volume(... volume=0..100 ...)` absolute API 不变。
  - explicit Tivoo 不读 Denon；auto/receiver 只读一次 Denon state。

- [ ] **Step 1: 写 receiver percentage RED tests**
  - current `volume_level=0.45` + default up → exactly one `volume_set(0.50)`。
  - current `0.45` + `amount_percent=10` up → `0.55`。
  - current `0.03` - 5 → clamp `0.0`；current `0.97` + 5 → clamp `1.0`。
  - 不调用 `volume_up/down`。
  - state read 次数仍为 1。

- [ ] **Step 2: 写 receiver volume unknown RED tests**
  - state=on 但无 `volume_level`、bool、非数字、超出 `0..1` → `receiver_volume_unknown`。
  - 不调用 receiver volume service，不 fallback Tivoo。

- [ ] **Step 3: 写 Tivoo amount RED tests**
  - cache 50 + default up → 55。
  - cache 50 + explicit 10 down → 40。
  - 继续 clamp 0..100；cache unknown 仍 `tivoo_volume_unknown`。

- [ ] **Step 4: 最小实现 Router**
  - target resolution 返回/保留本次已经读取的 receiver `State`，不得为 relative receiver 再 `hass.states.get()` 第二次。
  - receiver relative 一次 `media_player.volume_set`；不 loop native step。
  - absolute receiver 仍直接 `volume_set(volume/100)`，不改变现有语义。

- [ ] **Step 5: 扩展 Qwen Tool schema 与 description**
  - `amount_percent` optional default 5。
  - description 明确“用户说 10% 就传 10；只说一点/大一点/小一点则省略或传 5；不要拆成多次 Tool call”。

- [ ] **Step 6: Tool schema/delegation GREEN tests**
  - 接受 1、5、10、100；拒绝 0、101、float、bool。
  - 未提供 amount 时 Router 收到 5。
  - 同一动作仍只调用一个 dedicated Tool。

- [ ] **Step 7: 定向 GREEN**

Run:
```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo/test_local_volume.py \
  tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py -q
```

Expected: all pass。

- [ ] **Step 8: Commit**

```bash
git add homeassistant/custom_components/tivoo/local_volume.py \
        homeassistant/custom_components/tivoo/llm.py \
        tests/homeassistant/custom_components/tivoo/test_local_volume.py \
        tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py
git commit -m "fix(tivoo): support percentage listening volume"
```

---

### Task B9.1-4：移除旧 Tivoo generic volume sentence 抢路由

**Files:**
- Modify: `deploy/nas/config/homeassistant/custom_sentences/zh-CN/tivoo_local_fastpath.yaml`
- Create/Test: `tests/homeassistant/custom_components/tivoo/test_local_sentence_contract.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_local_volume.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py`

**Interfaces:**
- Consumes: local route order `music quick → listening volume quick → sentence triggers → HA local intents → Qwen`。
- Produces: `TivooSetVolume` 只拥有明确 Tivoo device-qualified sentences；generic complex volume expression 在 strict matcher miss 后不会再被 Tivoo intent 抢走。

- [ ] **Step 1: 写 sentence contract RED test**
  - 读取 tracked `tivoo_local_fastpath.yaml`。
  - `TivooSetVolume` 每个剩余 sentence 必须包含 `<tivoo_local_device>`。
  - 不允许无设备限定的 generic volume/max/mute sentence 留在 `TivooSetVolume`。

- [ ] **Step 2: 删除无设备限定 TivooSetVolume rules**
  - 保留明确 Tivoo/瓦力/小电视等 `<tivoo_local_device>` 规则。
  - 不改 brightness/screen/countdown 等无关 intents。
  - 不修改 `tivoo_intent_scripts.yaml` 的 raw `TivooSetVolume` action；它仍作为 explicit Tivoo intent 的执行器。

- [ ] **Step 3: 固化 fallback 行为**
  - `音量调到 50%` strict matcher 仍本地进入 Router。
  - `音量调到五十`、`把音量调到50%`、`把音量调大10%` 如 strict matcher 未命中，必须继续 Qwen fallback；不得直接 `tivoo.set_volume`。
  - 明确 `Tivoo 音量调到五十` 仍允许 explicit Tivoo sentence 处理。

- [ ] **Step 4: 定向 GREEN**

Run:
```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh \
  tests/homeassistant/custom_components/tivoo/test_local_sentence_contract.py \
  tests/homeassistant/custom_components/tivoo/test_local_volume.py \
  tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py -q
```

Expected: all pass。

- [ ] **Step 5: Commit**

```bash
git add deploy/nas/config/homeassistant/custom_sentences/zh-CN/tivoo_local_fastpath.yaml \
        tests/homeassistant/custom_components/tivoo/test_local_sentence_contract.py \
        tests/homeassistant/custom_components/tivoo/test_local_volume.py \
        tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py
git commit -m "fix(tivoo): route generic volume through listening router"
```

---

### Task B9.1-5：软件总回归、最小生产部署与受限实机验收

**Files:**
- Update: `docs/superpowers/reports/2026-12-01-denon-avr-integration-acceptance.md`
- Runtime-only: NAS HA custom component files / `custom_sentences/zh-CN/tivoo_local_fastpath.yaml`
- Runtime-only: `/volume1/docker/qwen-audio-agent/config/frontend-mcp.json`

**Interfaces:**
- Consumes: B9.1-2～4 全部 GREEN。
- Produces: production `tivoo__StopListeningMusic` enabled；Adjust Tool 新 schema 可见；最终 B9.1 PASS/FAIL/GAP evidence。

- [ ] **Step 1: 软件总回归**

Run:
```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh \
  tests/homeassistant/custom_components/mpd_server \
  tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py \
  tests/homeassistant/custom_components/tivoo/test_local_volume.py \
  tests/homeassistant/custom_components/tivoo/test_local_sentence_contract.py \
  tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py \
  tests/homeassistant/custom_components/tivoo/test_assist_satellite.py \
  tests/homeassistant/custom_components/tivoo/test_display_state.py -q
node --test deploy/nas/qwen/tests/wait-ha-mcp.test.mjs
git diff --check
```

Expected: all pass；无产品代码 warning/error 新增。

- [ ] **Step 2: 只部署 B9.1 变更文件**
  - 对比本地/NAS hash 后仅复制实际变化的 Tivoo custom component 与 `tivoo_local_fastpath.yaml`。
  - 备份只留 NAS runtime backup，不进 Git。
  - HA 只进行一次必要 reload/restart，不做重复重启。

- [ ] **Step 3: 更新 Qwen frontend**
  - enable `tivoo__StopListeningMusic`。
  - timeoutMs 固定 `5000`，`maxResultBytes=32768`，`maxCallsPerTurn=1`。
  - `tivoo__AdjustListeningVolume` 继续 enabled / `timeoutMs=2000`；其 schema 应自动出现 `amount_percent`。
  - 三个 raw volume Tools 继续 disabled。
  - cold-start gate 增加/确认新 Stop Tool 为 required enabled Tool 后再启动 Gateway。

- [ ] **Step 4: 真实 tools/list / frontend 只读验收**
  - `tivoo__StopListeningMusic` exact name 存在。
  - Adjust schema 有 optional `amount_percent` 1..100/default 5。
  - Set schema 保持 `volume 0..100`。
  - old raw volume Tools 仍在 HA 层、Qwen frontend 仍 disabled。
  - 无名称碰撞。

- [ ] **Step 5: 最小实机音量验收，不播放音乐**
  - 先只读记录 Denon 当前 power/volume。
  - 若 Denon 已 on：直接完成 receiver default +5%、explicit +10%、absolute 50% 的必要最小验证，随后恢复原音量；不为测试额外开机。
  - 若 Denon off 且确实需要 receiver 实测：最多执行一个受控 on→测试→off 周期；任意滚动 60 秒最多 2 次 power transition，且两次不得连续快速发生。
  - Tivoo generic/explicit 路由优先用 software/text evidence，不为此切换 Denon power。
  - 任何额外重复只为“再确认一次”的硬件动作禁止；证据不足则记 GAP。

- [ ] **Step 6: 最小 stop 实机验收**
  - 优先复用 Step 5 已经处于 on 的同一次受控周期，禁止另起多轮 power cycle。
  - MPD 置于 paused/可安全无声状态后直接调用 `tivoo__StopListeningMusic`：验证一次 pause service + 至多一次 Denon turn_off；最终 Denon off、MPD paused。
  - 再验证“暂停播放”只用软件/事件证据；不得为了证明“不关机”再次反复开关功放。
  - 若当前功放状态/现场条件不适合，stop 实机项记 GAP，不突破 power 限制。

- [ ] **Step 7: 更新 acceptance report**
  - 记录三项原故障的 root cause、修复 commit、软件测试、tools/list、frontend policy、实际 power transition 次数/时间。
  - 真实未执行项只能 GAP，不推断 PASS。
  - 明确是否还有旧 generic Tivoo volume sentence、native-step listening volume、stop→pause-only 残留。

- [ ] **Step 8: 最终 worktree 检查**

```bash
git status --short
git diff --check
git diff main...HEAD --stat
```

确认无 token、NAS backup、日志、PCM、缓存进入 Git。

- [ ] **Step 9: Commit B9.1 acceptance**

```bash
git add docs/superpowers/reports/2026-12-01-denon-avr-integration-acceptance.md
git commit -m "docs(denon): record B9.1 corrective acceptance"
```

**Stop after this commit. Do not merge/push unless explicitly requested.**

---

## Contract Coverage Map

| 合同范围 | Owning Batch |
|---|---|
| DAVR-C001～C015 权威/禁止边界 | 全局约束；B8/B9；B9.1 explicit-stop override |
| DAVR-C016～C021 Guard 触发/不触发 | B2，B3，B8；B9.1 保持 pause 与 stop 分离 |
| DAVR-C022～C042 Guard 状态机/异常 | B1，B9 |
| DAVR-C043～C055 MPD HA 接入/Context | B2，B3，B8，B9；B9.1 stop 仅复用标准 pause service |
| DAVR-C056～C074 Listening Volume Router/cache | B4，B9；B9.1 percentage relative override |
| DAVR-C075～C081 本地 volume route | B5，B9；B9.1 generic Tivoo sentence deconflict |
| DAVR-C082～C095 Qwen/Assist MCP | B6/B9；B9.1 amount_percent + StopListeningMusic |
| DAVR-C096～C112 stable error/local TTS/MCP error | B3～B6；B7；B9 |
| DAVR-C113～C119 Tivoo error display | B7，B9 |
| DAVR-C120～C128 Context/timeout/concurrency | B0，B1～B4，B8，B9 |
| DAVR-C129～C134 Denon 实机 preflight | B0 |
| DAVR-C135～C136 Tool catalog/MCP timeout | B9（依赖 B6 Tool 注册与 B0 timing） |
| DAVR-C137～C146 performance/non-regression | B8，B9 |

## Execution Summary

```text
B0  X1200W/HA timing preflight + timeout freeze
 ↓
B1  Denon Playback Guard core
 ↓
B2  standard media_player play/next/previous guarded
 ↓
B3  play_song/collection/random + MPD LLM Tool guarded
 ↓
B4  Listening Volume Router + Tivoo last-successful cache
 ↓
B5  local volume quick route + safe local failure speech
 ↓
B6  dedicated Assist MCP listening-volume Tools
 ↓
B7  error display precedence + Qwen failed-tool wiring
 ↓
B8  mocked software contract acceptance + static audit
 ↓
B9  NAS/HA/Qwen/AVR real deployment + final acceptance
 ↓
B9.1 explicit stop + percentage volume + generic volume route correction
```

分批原则：
- B0 先消除 timeout/时序猜测，避免 Guard 实现后再返工等待模型。
- B1～B3 只处理“播放前准备功放”，不碰音量和语音 UI。
- B4～B6 只处理“音量目标路由”，先 Router 后 matcher/Tool，避免本地与 Qwen 各写一套判断。
- B7 单独处理错误语音/显示接线，避免 display 生命周期问题与业务 state machine 混在一起。
- B8 在生产部署前完成纯软件闭环；B9 才允许改真实 Qwen frontend policy 和做硬件验收。
- 每批都有单独测试、提交和停止点；实际问题只回到 owning batch 修复，不跨批扩大架构。
