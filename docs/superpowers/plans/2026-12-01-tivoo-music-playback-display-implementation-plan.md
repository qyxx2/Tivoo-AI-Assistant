# Tivoo 音乐播放常驻显示、全局功放音量提示与语音 Duck Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不改变 MPD-Server 音乐业务、Denon Playback Guard、Listening Volume Router 和现有语音链语义的前提下，为 Tivoo 增加基于真实 HA 状态的音乐常驻显示、全局 Denon 音量提示，以及 confirmed wake 后全输入源通用的 38% ReceiverVolumeDuck 与安全恢复。

**Architecture:** 新功能拆为三个独立职责：纯显示帧构造、只读 HA 状态的 `MusicDisplayObserver`、只负责 Denon `media_player.volume_set` 的 `ReceiverVolumeDuck`。Observer 通过 HA entity/state 事件驱动 MPD late binding、联合播放状态、进度、切歌与音量 overlay；Duck 独立监听同一 Denon 实体并由现有 `AudioSessionCoordinator` 的 confirmed-wake / follow-up / response-playback / session-finalization 生命周期驱动。两者都接入现有 `ExpressionCoordinator` / HA runtime，不建立第二套音乐、功放或显示权威。

**Tech Stack:** Home Assistant custom integration / Python asyncio / HA entity registry + state events / HA media_player services / existing Tivoo semantic command adapter / Pillow 16×16 rendering / pytest。

**Spec:**
- `docs/superpowers/specs/2026-12-01-tivoo-music-playback-display-design.md`
- `docs/superpowers/specs/2026-12-01-tivoo-music-playback-display-contract-matrix.md`

**Planning base:** `feature/denon-avr-integration` 当前工作树；设计与合同矩阵为本计划权威输入。

## Global Constraints

- MPD-Server 继续是 Song / Queue / Playback / AutoPlay / position 唯一音乐业务权威；本功能不得修改 MPD-Server 后端、直连 MPD 6600 或新增 MPD mutation。
- Denon 固定实体继续为 `media_player.ke_ting_denon_avr_x1200w`；音乐显示输出链只看 `state == on && source == CBL/SAT`，`DIRECT` 不是显示门槛。
- `MusicDisplayObserver` 只读 HA 状态并维护 display intents；不得调用 Playback Guard、Denon power/source/mode、Queue/AutoPlay 或 raw SPP。
- `ReceiverVolumeDuck` 唯一允许的设备 mutation 是标准 HA `media_player.volume_set`；不得 pause/resume MPD、turn_on/turn_off Denon、切 source/mode 或使用 mute。
- `RECEIVER_DUCK_VOLUME = 0.38` 是上限：原音量 <=38% 时绝不提高到 38%。
- Denon native volume step 已由现有 preflight 证明为 HA `volume_level` 标尺 ±0.005；pending restore 相等判断使用 `DUCK_VOLUME_EPSILON = 1e-4`，只容忍浮点表示误差，显著小于一个真实档位。
- MPD/Denon 连接可用性只看 HA 实体状态；不得新增固定网络轮询、周期 entity-registry 扫描或恢复 retry loop。
- MPD late binding 必须事件驱动；Tivoo 启动时找不到唯一 MPD entity 先 fail-closed，实体后续出现时自动绑定。
- ScreenPowerGate 高于全部新增内容；核心会话状态 `WAKE_CONFIRMED / SPEAKING / TOOLUSE / THINKING / ACTIVE_LISTENING / FOLLOWUP_WAIT` 高于新增音乐/音量层。
- `AI_MOOD` 与 `EXPLICIT_CONTENT` 保持当前相对顺序，不借本功能重排既有非核心显示语义。
- 切歌 dedupe V1 使用稳定可见元数据 `(media_title, media_artist, media_album_name)`；不把 position、position_updated_at 或可能后到的 playback observation duration 放入 key。
- 每批只修改本批 owning scope；发现设计/合同与真实接口不符时停在当前批修订计划/合同，不跨批静默扩展。
- B0～B7 不进行真实设备部署；B8 软件门禁通过后才能进入 B9。
- 当前 worktree 无独立 `.venv` 时，测试统一使用：
  `PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh ...`

## Review Focus

以下五类问题最容易在普通 happy-path 测试中漏掉，所属批次必须显式覆盖：

1. **MPD 晚于 Tivoo 出现或运行中消失**：B1 必须证明 event-driven late binding 能自动绑定/解绑，候选不唯一时 fail-closed，且没有 poll timer。
2. **同一首歌只更新 position/duration observation**：B2 必须证明不会被误判为切歌；identity key 不使用 position/updated_at/duration observation。
3. **Duck 自己的 38% 状态回报**：B5 必须证明 own-write 不会把 `restore_volume` 覆盖成 38%，也不会形成 re-duck loop。
4. **response completed 后进入 follow-up / successor turn**：B7 必须证明不会先 restore 再重新 duck；新 turn 只转移 ownership。
5. **Duck 成功后 Denon 掉线**：B5 必须证明只有记录到真实 `duck_observed_volume` 才允许 pending restore；重连后哪怕只差 0.005 也取消旧恢复意图。

## Planned File Structure

### 新增

- `homeassistant/custom_components/tivoo/music_display_rendering.py`
  - 只负责音乐 playing/paused、receiver volume、track announcement 的 16×16 semantic command 构造。
- `homeassistant/custom_components/tivoo/music_display.py`
  - `MusicDisplayObserver`：MPD late binding、MPD/Denon state observer、进度 timer、track announcement、volume overlay。
- `homeassistant/custom_components/tivoo/receiver_duck.py`
  - `ReceiverVolumeDuck`：38% 上限、own-write 区分、用户外部音量意图、一次性 pending restore。
- `tests/homeassistant/custom_components/tivoo/test_music_display_rendering.py`
- `tests/homeassistant/custom_components/tivoo/test_music_display.py`
- `tests/homeassistant/custom_components/tivoo/test_receiver_duck.py`
- `docs/superpowers/reports/2026-12-01-tivoo-music-playback-display-acceptance.md`

### 修改

- `homeassistant/custom_components/tivoo/display_state.py`
  - 新增 `RECEIVER_VOLUME / TRACK_ANNOUNCEMENT / MUSIC_PLAYBACK` intents，并冻结完整优先级。
- `tests/homeassistant/custom_components/tivoo/test_display_state.py`
  - 新优先级、非 session intent、ScreenPowerGate/SPP replay 回归。
- `homeassistant/custom_components/tivoo/__init__.py`
  - 创建/start/close MusicDisplayObserver 与 ReceiverVolumeDuck；卸载顺序。
- `homeassistant/custom_components/tivoo/assist_satellite.py`
  - 注入 ReceiverVolumeDuck；只在真实 confirmed wake 和最终会话边界接线。
- `tests/homeassistant/custom_components/tivoo/test_assist_satellite.py`
  - confirmed-wake / playback / follow-up / interruption / cleanup Duck 生命周期。
- 仅在现有生命周期回归暴露真实兼容问题时，允许更新相关 `test_p68_* / test_qwen_lifecycle.py / test_tts_lifecycle.py`；不得提前扩大。

---

# B0：显示素材与 ExpressionCoordinator 新 intent 基础

**本批目标：** 只建立 16×16 画面构造和显示仲裁能力；不监听 MPD/Denon，不做 Duck。

**Files:**
- Create: `homeassistant/custom_components/tivoo/music_display_rendering.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_music_display_rendering.py`
- Modify: `homeassistant/custom_components/tivoo/display_state.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_display_state.py`

**Interfaces:**

```python
def build_music_playing_command(segment: int | None) -> TivooCommand: ...
def build_music_paused_command(segment: int | None) -> TivooCommand: ...
def build_receiver_volume_command(percent: int) -> TivooCommand: ...
def build_track_announcement_command(title: str) -> tuple[TivooCommand, float]: ...
```

新增 `DisplayState`：
- `RECEIVER_VOLUME`
- `TRACK_ANNOUNCEMENT`
- `MUSIC_PLAYBACK`

最终 precedence：

```text
ERROR
WAKE_CONFIRMED
SPEAKING
TOOLUSE
THINKING
ACTIVE_LISTENING
FOLLOWUP_WAIT
RECEIVER_VOLUME
EXPLICIT_CONTENT
AI_MOOD
TRACK_ANNOUNCEMENT
MUSIC_PLAYBACK
IDLE
```

`SESSION_STATES` 改为显式集合 `{ERROR, WAKE_CONFIRMED, SPEAKING, TOOLUSE, THINKING, ACTIVE_LISTENING, AI_MOOD, FOLLOWUP_WAIT}`，不能继续用“所有 enum 减 EXPLICIT/IDLE”的定义，否则三个新增全局 intents 会被错误当成 generation-owned session state。

**Consumes:** TMPD-C104～C115。

**Produces:** 后续 observer 可直接提交四类 semantic display command；新全局 intents 不依赖 voice generation。

- [ ] **Step 1: 写 rendering 失败测试**
  - playing command：3～4 帧、本地循环帧均为 16×16；segment=None 不伪造 0%。
  - segment=0/8/16 时底部 16 格对应空/半/满。
  - paused command：静态大号 `Ⅱ`，底部沿用同一 segment 语义，不包含旋转多帧。
  - receiver volume：0 / 45 / 100 都是单屏静态 16×16，`100` 不滚动、不越界。
  - track announcement：文本严格为 `正在播放：<title>`，复用 `gen_text_frames`，返回 TTL = delays 总和秒数，只滚动一轮。

- [ ] **Step 2: 运行 rendering 测试确认失败**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_music_display_rendering.py -q
```

Expected: FAIL（模块/函数尚不存在）。

- [ ] **Step 3: 实现纯 rendering helper**
  - 不访问 hass、MPD、Denon、transport。
  - playing 使用本地多帧 animation；不实现频谱。
  - volume 数字使用固定静态像素布局，不依赖 scrolling text。
  - announcement 只用现有 CJK renderer，不增加文字队列。

- [ ] **Step 4: 写 DisplayState precedence 失败测试**
  - 核心 voice states 均压过 `RECEIVER_VOLUME`。
  - `RECEIVER_VOLUME > EXPLICIT_CONTENT > AI_MOOD > TRACK_ANNOUNCEMENT > MUSIC_PLAYBACK > IDLE`。
  - `ERROR` 继续最高。
  - `MUSIC_PLAYBACK / TRACK_ANNOUNCEMENT / RECEIVER_VOLUME` 不要求 active generation。
  - begin/end generation 不能清除这些全局 intents。
  - ScreenPowerGate off 时新增 intent 只更新 desired，不发送点亮。
  - SPP reconnect 仍由现有 desired replay 恢复 winner。

- [ ] **Step 5: 修改 ExpressionCoordinator**
  - 新增 enum states。
  - 把 `SESSION_STATES` 改成显式现有 voice/session 集合，保留 ERROR/AI_MOOD 的当前 ownership 语义。
  - 不改变已有 voice states 彼此顺序；只把 FOLLOWUP_WAIT 放在新增层之上以满足合同。

- [ ] **Step 6: 运行本批测试**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_music_display_rendering.py   tests/homeassistant/custom_components/tivoo/test_display_state.py -q
```

Expected: PASS。

- [ ] **Step 7: Commit**

```bash
git add   homeassistant/custom_components/tivoo/music_display_rendering.py   homeassistant/custom_components/tivoo/display_state.py   tests/homeassistant/custom_components/tivoo/test_music_display_rendering.py   tests/homeassistant/custom_components/tivoo/test_display_state.py
git commit -m "feat(tivoo): add music display intents"
```

**Stop after this commit.**

---

# B1：MusicDisplayObserver 基础、联合状态与 MPD late binding

**本批目标：** 建立只读 observer 和事件驱动 MPD entity 生命周期，只实现 playing/paused/none 常驻状态；暂不做进度插值、切歌提示和 volume overlay。

**Files:**
- Create: `homeassistant/custom_components/tivoo/music_display.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_music_display.py`

**Interfaces:**

```python
class MusicDisplayObserver:
    def __init__(
        self,
        hass: HomeAssistant,
        display: ExpressionCoordinator,
        *,
        denon_entity_id: str = DENON_ENTITY_ID,
    ) -> None: ...

    async def async_start(self) -> None: ...
    async def async_close(self) -> None: ...
```

内部发现规则固定：
- entity registry 中 `domain == media_player` 且 `platform == "mpd_server"`；
- 同时必须已有 HA state；
- 恰好 1 个才绑定；
- 0 个或 >1 个均 fail-closed。

late binding 使用当前 HA 已确认可用的原生事件 helper：
- `async_track_state_added_domain(hass, media_player.DOMAIN, ...)`
- `async_track_state_removed_domain(hass, media_player.DOMAIN, ...)`
- `hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, ...)` 用于 registry create/update/remove 后重新执行唯一实体发现；
- 绑定后使用 `async_track_state_change_event` 监听当前 MPD entity；
- 禁止固定 timer/周期扫描。

Denon 固定实体可直接用 `async_track_state_change_event` 监听；即使启动时 state 尚不存在，后续首次 state event 也能重新 reconcile。

**Consumes:** TMPD-C001～C026、C116～C123、C132～C135、C137、C140；B0 intents/rendering。

**Produces:** `MusicDisplayObserver` 能可靠维护 `MUSIC_PLAYBACK(playing|paused)` 或 clear。

- [ ] **Step 1: 写联合状态表测试**
  - MPD playing + Denon on/CBL-SAT → playing。
  - MPD paused + Denon on/CBL-SAT → paused。
  - Denon off / wrong source / unavailable / unknown / missing → clear。
  - MPD idle / unavailable / unknown/unrecognized → clear。
  - sound_mode 改变不影响常驻层。
  - MPD 已 playing 时 Denon source 切入/切出 CBL/SAT 立即建立/撤销。
  - MPD 已 paused 时 Denon off→on/CBL-SAT 立即出现 paused。

- [ ] **Step 2: 写启动 baseline 测试**
  - 启动已有唯一 MPD entity：立即按最新 MPD + Denon state 建立 playing/paused/none。
  - 不产生 track announcement。
  - Denon state 缺失只 fail-closed，不报语音错误、不发任何 service。

- [ ] **Step 3: 写 late-binding 测试**
  - Tivoo observer start 时没有 MPD entity → MUSIC_PLAYBACK clear。
  - 后续 media_player state/entity 出现且唯一 → 自动绑定并 reconcile。
  - 已绑定 entity 删除 → 清除 intent，回到 late binding。
  - 第二个合法 mpd_server media_player 出现 → 解绑并 fail-closed。
  - 恢复为唯一候选 → 自动重新绑定。
  - 测试只通过事件触发，不调用 sleep/poll helper。

- [ ] **Step 4: 运行 B1 测试确认失败**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_music_display.py -q
```

Expected: FAIL（observer 尚不存在）。

- [ ] **Step 5: 实现 observer discovery + listeners**
  - listener callback 只读取 HA 内存 state/registry。
  - candidate 变化时解绑旧 MPD state listener，再按唯一规则绑定。
  - observer 不调用任何 HA service。
  - callback 异常只记录 warning，不转为播放控制。

- [ ] **Step 6: 实现 playing/paused/none reconcile**
  - playing/paused 先使用 `segment=None` command；B2 再接进度。
  - 同一语义 command 不做无意义重复写，依赖 Coordinator 现有去重。
  - wrong source 不调用 Playback Guard。

- [ ] **Step 7: 实现 `async_close`**
  - unsubscribe Denon listener。
  - unsubscribe late-binding / registry listeners。
  - unsubscribe 当前 MPD listener。
  - clear `MUSIC_PLAYBACK`。
  - B2 新增 progress timer 后继续扩展此 close，不在 B1 预埋额外机制。

- [ ] **Step 8: 运行本批测试**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_music_display.py   tests/homeassistant/custom_components/tivoo/test_display_state.py -q
```

Expected: PASS。

- [ ] **Step 9: Commit**

```bash
git add   homeassistant/custom_components/tivoo/music_display.py   tests/homeassistant/custom_components/tivoo/test_music_display.py
git commit -m "feat(tivoo): observe global music playback state"
```

**Stop after this commit.**

---

# B2：16 格进度与切歌 announcement

**本批目标：** 在 B1 observer 上增加本地 progress timer 与一次性切歌提示；仍不做 Denon volume overlay。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/music_display.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_music_display.py`

**Interfaces:**

内部纯函数固定为：

```python
def _progress_segment(position: float, duration: float) -> int: ...
def _track_identity(state: State) -> tuple[str | None, str | None, str | None] | None: ...
```

track identity 只使用：
- `media_title`
- `media_artist`
- `media_album_name`

不使用 duration / position / updated_at，避免同一首歌 observation 更新误报切歌。

**Consumes:** TMPD-C027～C045；B1 observer。

**Produces:** playing/paused 常驻画面带权威 16 格进度；真正换曲时一次 `TRACK_ANNOUNCEMENT`。

- [ ] **Step 1: 写 progress 纯函数测试**
  - position 0 / 50 / 100，duration 100 → 0 / 8 / 16。
  - <0 / >duration clamp 0..16。
  - duration<=0 / 非数字由 caller 判无效，不伪造 0%。

- [ ] **Step 2: 写 playing timer 测试**
  - 仅 playing + active receiver path + valid duration/position/updated_at 时存在 timer。
  - timer 只安排到下一 segment 边界，不每秒刷新。
  - timer callback 不读取网络、不调用 HA service。
  - 新 MPD state snapshot 到达时 cancel 旧 timer 并重算。
  - pause/off/wrong source/unavailable/close 立即 cancel timer。

- [ ] **Step 3: 写 paused/data-missing 测试**
  - paused 使用当前 authoritative position 固定 segment。
  - timer 不存在。
  - duration/position/updated_at 任一无效时 playing/paused 主体仍显示，但 segment=None。

- [ ] **Step 4: 写 track identity/announcement 测试**
  - title/artist/album 改变且 Denon on+CBL-SAT、MPD playing → 一次 announcement。
  - 同曲 position/duration observation 更新 → 0 次 announcement。
  - pause→resume 同 identity → 0 次。
  - source 从别处切回 CBL/SAT、identity 未变 → 0 次。
  - observer startup/rebind 只建立 identity baseline → 0 次。
  - active receiver path 下 identity 在 paused 时变化：记录 pending；随后同曲进入 playing 时只播一次。
  - identity 变化发生时 receiver path 不 active → 不建立待播 announcement；以后单纯 source 切回不补播。
  - `media_title` 缺失时不显示空标题 announcement。

- [ ] **Step 5: 写 voice 覆盖测试**
  - identity 变化时已有 active voice generation → 更新 baseline/MUSIC_PLAYBACK snapshot，但不创建 `TRACK_ANNOUNCEMENT`。
  - voice 结束后不补旧提示。
  - 正常 announcement TTL 完成后回落到最新 MUSIC_PLAYBACK。

- [ ] **Step 6: 实现 progress timer + track state**
  - timer 只用 HA loop 本地调度。
  - announcement command/TTL 复用 B0 builder。
  - 不创建 announcement queue。

- [ ] **Step 7: 运行本批测试**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_music_display.py   tests/homeassistant/custom_components/tivoo/test_music_display_rendering.py   tests/homeassistant/custom_components/tivoo/test_display_state.py -q
```

Expected: PASS。

- [ ] **Step 8: Commit**

```bash
git add   homeassistant/custom_components/tivoo/music_display.py   tests/homeassistant/custom_components/tivoo/test_music_display.py
git commit -m "feat(tivoo): add music progress and track notice"
```

**Stop after this commit.**

---

# B3：全局 Denon 音量 overlay

**本批目标：** 让同一个 MusicDisplayObserver 基于 Denon HA 实体真实 `volume_level` 驱动 1.5 秒全局提示；不和 Duck 建立专用 UI 通道。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/music_display.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_music_display.py`

**Consumes:** TMPD-C046～C058；B0 `RECEIVER_VOLUME` intent。

**Produces:** 任意入口引发的真实 Denon 音量变化都统一进入现有 Coordinator。

- [ ] **Step 1: 写 baseline 测试**
  - observer start 时 valid volume 只建立 baseline，0 次 overlay。
  - unavailable/unknown/missing → baseline unknown。
  - unavailable/unknown → valid 只重新建立 baseline，0 次 overlay。
  - state/source/sound_mode/mute 单独变化不触发。

- [ ] **Step 2: 写有效音量变化测试**
  - valid A → valid B 且不同：`RECEIVER_VOLUME` TTL=1.5s。
  - A → A：0 次。
  - 0.45 → 0.50 显示整数 50。
  - MPD idle/paused/offline、Denon source 非 CBL/SAT 时仍照常提示。

- [ ] **Step 3: 写连续变化测试**
  - 1.5s 内 40→45→50：Coordinator 只持有最新 50 command，expiry 从最后一次重新计时。
  - 不排队 40/45。
  - voice 覆盖时 TTL 仍真实流逝；voice 结束后过期值不重新出现。

- [ ] **Step 4: 写 ScreenPowerGate 测试**
  - screen off 时 volume change 更新 intent/baseline，但不发送 set_screen_power(on) 或 display command。
  - gate 恢复时仅按仍未过期的 desired 状态处理；过期值不复活。

- [ ] **Step 5: 实现 Denon volume baseline/overlay**
  - 复用 B1 已有 Denon state listener，不新增第二个 observer listener。
  - volume 有效条件：非 bool 数值且 0.0..1.0。
  - percent 使用 `round(level * 100)` 后 clamp 0..100。
  - 不区分变化来源；Duck 自己的真实状态回报也走同一逻辑。

- [ ] **Step 6: 运行本批测试**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_music_display.py   tests/homeassistant/custom_components/tivoo/test_display_state.py -q
```

Expected: PASS。

- [ ] **Step 7: Commit**

```bash
git add   homeassistant/custom_components/tivoo/music_display.py   tests/homeassistant/custom_components/tivoo/test_music_display.py
git commit -m "feat(tivoo): show global receiver volume"
```

**Stop after this commit.**

---

# B4：ReceiverVolumeDuck 核心与 38% 上限

**本批目标：** 先实现完全独立、可单测的 Duck ownership 和首次/延迟 Duck；暂不接 Assist 生命周期，不实现外部用户音量重写和掉线 pending restore。

**Files:**
- Create: `homeassistant/custom_components/tivoo/receiver_duck.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_receiver_duck.py`

**Interfaces:**

```python
RECEIVER_DUCK_VOLUME = 0.38
DUCK_VOLUME_EPSILON = 1e-4

class ReceiverVolumeDuck:
    def __init__(
        self,
        hass: HomeAssistant,
        *,
        entity_id: str = DENON_ENTITY_ID,
        duck_volume: float = RECEIVER_DUCK_VOLUME,
    ) -> None: ...

    async def async_start(self) -> None: ...
    async def async_begin(self, owner_id: str) -> None: ...
    async def async_finish(self, owner_id: str) -> None: ...
    async def async_close(self) -> None: ...
```

ownership 语义：
- 组件内部使用一个 `asyncio.Lock` 串行 begin / state-triggered re-duck / finish / close，避免异步 service 与 state callback 互相越过；
- inactive → `async_begin(owner)` 建立一次会话 ownership；
- active → `async_begin(new_owner)` 只把 ownership 转移给 successor/follow-up turn，不 restore、不重读旧 restore baseline；
- stale owner 的 `async_finish(old_owner)` 必须无效；
- matching owner finish 才允许最终释放。

**Consumes:** TMPD-C059～C071、C134。

**Produces:** confirmed-wake 可以调用的独立 Duck primitive。

- [ ] **Step 1: 写首次 begin 测试**
  - Denon on + 0.50 → capture restore=0.50；exactly one `volume_set(0.38)`。
  - Denon on + 0.38 / 0.25 → 0 service，绝不提高；ownership 仍 active。
  - source/sound_mode 任意值都不影响结果。
  - Denon off/unavailable/unknown/missing/invalid volume → 0 service、0猜值。

- [ ] **Step 2: 写 service failure 测试**
  - `volume_set(0.38)` 抛错：不循环 retry。
  - 不把“请求已发”当成已成功 Duck。
  - matching finish 不发送虚假 restore。

- [ ] **Step 3: 写延迟 on 测试**
  - begin 时 Denon off → ownership active 但未捕获 restore。
  - 会话期间首次 state 变 on + valid 0.55 → capture restore=0.55 并 one-shot duck 0.38。
  - 后续普通 state/source/mode event 不重复首次 duck。

- [ ] **Step 4: 写 ownership 转移测试**
  - active owner A → `async_begin(B)` 不恢复、不再次把 38 写一遍。
  - `async_finish(A)` inert。
  - `async_finish(B)` 才进入最终释放。
  - 无 active ownership 时 finish no-op。

- [ ] **Step 5: 实现基础 Duck**
  - `async_start` 监听固定 Denon entity state changes。
  - `async_begin` 只读取 HA 内存 state。
  - 自身 `volume_set` 使用明确 `Context`，为 B5 own-write 区分保留 bounded pending-write metadata。
  - begin / 延迟 Duck / finish / close 全部通过同一 `asyncio.Lock` 串行；state callback 只调度有界异步处理，不在同步 callback 内阻塞。
  - 本批 finish 只实现“当前 Denon on + valid volume 且本组件确实 ducked → one-shot restore”；B5 再补外部意图/pending。

- [ ] **Step 6: 运行本批测试**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_receiver_duck.py -q
```

Expected: PASS。

- [ ] **Step 7: Commit**

```bash
git add   homeassistant/custom_components/tivoo/receiver_duck.py   tests/homeassistant/custom_components/tivoo/test_receiver_duck.py
git commit -m "feat(tivoo): add receiver volume duck core"
```

**Stop after this commit.**

---

# B5：Duck 外部音量意图、own-write 区分与 pending restore

**本批目标：** 完成 ReceiverVolumeDuck 的全局音量意图追踪、38% 上限重施加和 Denon 掉线后的单次安全恢复。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/receiver_duck.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_receiver_duck.py`

**Consumes:** TMPD-C072～C078、C092～C103；B4 Duck core。

**Produces:** Duck 的完整独立状态机，B6/B7 只负责生命周期接线。

- [ ] **Step 1: 写 own-write 区分测试**
  - Duck 发出的 `volume_set(0.38)` 使用 own Context/pending-write 标识。
  - matching HA state 回报 0.38：更新 `duck_observed_volume`，不把 `restore_volume` 改成 0.38。
  - own restore state 回报不成为新的外部意图。
  - own write 状态事件不能触发 re-duck loop。

- [ ] **Step 2: 写外部 >38% 测试**
  - 初始 restore 0.50，duck observed 0.38。
  - 外部 context 报 0.60 → restore=0.60 → exactly one 再 duck 0.38。
  - matching finish → exactly one restore 0.60。

- [ ] **Step 3: 写外部 <=38% 测试**
  - 外部改 0.20 → restore=0.20，保持 0.20，0 次 re-duck。
  - finish 不把音量恢复到旧 0.50；若当前已等于最新 restore，可 no-op，绝不升高。

- [ ] **Step 4: 写实际 Duck observation 测试**
  - `duck_observed_volume` 只来自 HA matching own-write state event，不用死写 0.38。
  - service success 但未收到实际 state report 前，不能凭目标值创建安全 pending baseline。
  - Denon/HA 若回报量化值，则保存该真实值。

- [ ] **Step 5: 写 pending restore 测试**
  - 已实际 observed duck → Denon unavailable → finish：建立一次 `pending_restore`。
  - 不启动 timer/retry。
  - 重连 on + volume 与 observed 值在 `1e-4` 内 → one-shot restore latest restore_volume。
  - restore success 或 failure 后都清 pending，不 retry。
  - 重连 off → cancel pending。
  - 重连差 0.005（一个真实 Denon step）→ cancel pending，0 restore。
  - service 成功但从未得到 duck_observed_volume 就掉线 → 不猜 0.38，不建立可执行 pending restore。

- [ ] **Step 6: 实现外部意图与 pending state**
  - bounded own-write metadata 只保留当前必要 write，不形成历史队列。
  - external volume change 更新 latest restore。
  - `math.isclose(..., abs_tol=1e-4, rel_tol=0)` 或等价严格比较。
  - pending 只监听已有 Denon state listener 的 available event。

- [ ] **Step 7: 扩展 async_close**
  - active 且当前 Denon on/valid、确实 ducked：最多一次恢复 latest restore。
  - off/unknown/unavailable 时 unload 不开机、不 retry、不持久化 pending。
  - unsubscribe Denon listener；清 owner/pending/write metadata。

- [ ] **Step 8: 运行本批测试**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_receiver_duck.py -q
```

Expected: PASS。

- [ ] **Step 9: Commit**

```bash
git add   homeassistant/custom_components/tivoo/receiver_duck.py   tests/homeassistant/custom_components/tivoo/test_receiver_duck.py
git commit -m "feat(tivoo): track receiver duck restore intent"
```

**Stop after this commit.**

---

# B6：Tivoo runtime 创建、启动与卸载接线

**本批目标：** 把已经独立通过单测的 Observer 和 Duck 放入 Tivoo runtime；不接 confirmed-wake 语音生命周期。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`（只做依赖注入参数，不接生命周期）
- Modify/Create tests only as needed:
  - `tests/homeassistant/custom_components/tivoo/test_music_display.py`
  - `tests/homeassistant/custom_components/tivoo/test_receiver_duck.py`
  - `tests/homeassistant/custom_components/tivoo/test_assist_satellite.py`

**Runtime keys:**
- `runtime["music_display_observer"]`
- `runtime["receiver_volume_duck"]`

**Consumes:** TMPD-C124～C131；B1～B5。

**Produces:** integration load/unload 生命周期真实持有两个组件；B7 可直接从 satellite 使用同一 Duck instance。

- [ ] **Step 1: 写 runtime wiring 测试**
  - setup 创建一个 observer 和一个 duck。
  - `display.async_start()` 后启动 observer/duck。
  - Assist satellite 构造拿到相同 `receiver_volume_duck` object。
  - 不新增后台 polling task。

- [ ] **Step 2: 写 unload 顺序测试**
  - 先卸载 assist platform，使 AudioSessionCoordinator 有机会结束 active turn。
  - 然后 `receiver_volume_duck.async_close()`（最终兜底最多一次恢复）。
  - 再 `music_display_observer.async_close()`（listeners/timer/intents 清理）。
  - 再 `display_coordinator.async_shutdown()`。
  - reload 后不保留旧 Duck owner/pending/track/volume baseline。

- [ ] **Step 3: 修改 runtime setup**
  - display 创建后创建 observer/duck 并放 runtime。
  - observer/duck 只使用 hass/display/Denon entity，不反向依赖 Assist entity。
  - startup failure fail-open 到主 Tivoo integration：记录明确日志并清理已启动组件；不得留下半注册 listener。

- [ ] **Step 4: 修改 Assist dependency injection**
  - `TivooAssistSatellite(..., receiver_volume_duck=runtime.get("receiver_volume_duck"))`。
  - `AudioSessionCoordinator` 保存引用，但本批不调用 begin/finish。

- [ ] **Step 5: 运行本批测试**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_music_display.py   tests/homeassistant/custom_components/tivoo/test_receiver_duck.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py -q
```

Expected: PASS。

- [ ] **Step 6: Commit**

```bash
git add   homeassistant/custom_components/tivoo/__init__.py   homeassistant/custom_components/tivoo/assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_music_display.py   tests/homeassistant/custom_components/tivoo/test_receiver_duck.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py
git commit -m "feat(tivoo): wire music observer and receiver duck runtime"
```

**Stop after this commit.**

---

# B7：confirmed wake、response playback、follow-up 与最终 Duck 恢复

**本批目标：** 只把现有语音生命周期边界接到 B5 Duck；不重写 Pipeline/TTS/PromptSoundPlayer 状态机。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_assist_satellite.py`
- Modify existing lifecycle tests only if needed:
  - `tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py`
  - `tests/homeassistant/custom_components/tivoo/test_qwen_lifecycle.py`
  - `tests/homeassistant/custom_components/tivoo/test_tts_lifecycle.py`

**Integration rule:**

新增 coordinator 私有 helper：

```python
def _receiver_duck_begin(self, turn: _Turn) -> None: ...
def _receiver_duck_finish(self, turn: _Turn) -> None: ...
```

helper 只调度同一个 runtime `ReceiverVolumeDuck`，Duck exception 必须记录但不能反抛破坏语音链。

confirmed wake 的唯一语义入口：
- `_start_turn(..., confirmed=True)` 新 owner；
- 已存在 WAKE_WORD turn 在 `WAKE_WORD_END` 真正成功且不重新建 turn 的分支；
- follow-up/successor `_start_turn` 转移现有 ownership，不重新 restore/capture。

最终 finish：
- 普通成功：现有 `_complete_response` 已等待 matching response playback completion；确认不进入 follow-up 后，最终 session end/cleanup 才 finish。
- stopped/interrupted/failed：不在 AUDIO_STATE 事件瞬间 restore；由当前 session 最终 cleanup finish。
- follow-up reason / successor turn：不 finish。

**Consumes:** TMPD-C079～C091；B5/B6。

**Produces:** 全链路 confirmed wake → Duck →真实 response lifecycle→最终 restore。

- [ ] **Step 1: 写“未确认不 Duck”测试**
  - VAD speech_start / wake candidate / candidate display：0 begin。
  - wake miss / no wake output：0 begin。
  - 只有真实 WAKE_WORD_END success 或 already-confirmed local start 才 begin。

- [ ] **Step 2: 写 confirmed wake 测试**
  - 新 confirmed turn 调 `async_begin(turn.context.id)` 一次。
  - prompt-before-command 分支即使重建 STT turn，也只转移 ownership，不恢复。
  - Duck failure 被隔离，不阻止 WAKE/LISTENING/STT。

- [ ] **Step 3: 写 response playback 边界测试**
  - ready/follow-up prompt playback 被 `PromptSoundPlayer.on_playback` 消费，不触发 Duck finish。
  - wrong playback_id 不影响 Duck。
  - `TTS_END` / Qwen logical complete 不触发 finish。
  - matching response `playing` 不 finish。
  - matching `completed` 只允许现有 `_complete_response` 继续判断 follow-up；不能在 callback 当场 restore。

- [ ] **Step 4: 写 follow-up 测试**
  - response completed + continue_conversation → Duck 保持。
  - follow-up prompt completed → 保持。
  - follow-up 新 turn → `async_begin(new_context_id)` 转移 owner，0 restore。
  - follow-up timeout/cancel → 最终 matching owner finish 一次。
  - 最终 follow-up response completed + no next follow-up → finish 一次。

- [ ] **Step 5: 写 interruption/successor 测试**
  - new turn supersedes old response：旧 stopped/interrupted 事件不 restore。
  - successor begin 转移 owner。
  - stale old session/on_end 不能 finish 新 owner。
  - 没有 successor 且 playback failed/stopped/interrupted → final cleanup finish 一次。

- [ ] **Step 6: 写 no-response/failure cleanup 测试**
  - response playback 从未产生、pipeline 在播音前结束 → final cleanup finish。
  - error TTS/ACK 自身失败仍不永久留在 38%。
  - finish exception 不破坏 session teardown。

- [ ] **Step 7: 实现 lifecycle wiring**
  - 不改变现有 `PromptSoundPlayer` 分类。
  - 不新增 Qwen/local 两套 Duck 逻辑。
  - 不在 `on_playback` 直接 restore；以现有 response completion + session finalization 决策 follow-up 后收口。
  - 所有异步 Duck 调用由 HA task 调度，异常有界记录。

- [ ] **Step 8: 运行本批测试**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_qwen_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_tts_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_receiver_duck.py -q
```

Expected: PASS。

- [ ] **Step 9: Commit**

```bash
git add   homeassistant/custom_components/tivoo/assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_qwen_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_tts_lifecycle.py
git commit -m "feat(tivoo): duck receiver during voice sessions"
```

**Stop after this commit.**

---

# B8：软件合同总验收与静态边界审计

**本批目标：** 在任何 NAS/HA 真实部署前，把 TMPD-C001～C140 在 mock HA / unit lifecycle 中闭环；只修 B0～B7 暴露出的 owning defect，不新增功能。

**Files:**
- Create: `docs/superpowers/reports/2026-12-01-tivoo-music-playback-display-acceptance.md`
- Product code only if a B0～B7 owning defect is exposed.

**Consumes:** B0～B7 全部产物。

**Produces:** 软件门禁 PASS/FAIL/GAP；只有软件 HARD ACCEPTANCE / HARD PERFORMANCE 无阻塞 GAP 才进入 B9。

- [ ] **Step 1: 跑新增专项**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_music_display_rendering.py   tests/homeassistant/custom_components/tivoo/test_music_display.py   tests/homeassistant/custom_components/tivoo/test_receiver_duck.py   tests/homeassistant/custom_components/tivoo/test_display_state.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py -q
```

Expected: PASS。

- [ ] **Step 2: 跑 voice/display 相关回归**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_p68_display.py   tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_p68_local_session.py   tests/homeassistant/custom_components/tivoo/test_qwen_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_qwen_realtime.py   tests/homeassistant/custom_components/tivoo/test_prompt_audio.py   tests/homeassistant/custom_components/tivoo/test_tts_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_services.py   tests/homeassistant/custom_components/tivoo/test_local_volume.py   tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py -q
```

Expected: PASS。

- [ ] **Step 3: 跑 MPD HA integration 回归**

```bash
PYTHON=/home/Gold/WorkSpace/Tivoo-AI-Assistant/.venv/bin/python ./scripts/test-ha.sh   tests/homeassistant/custom_components/mpd_server -q
```

Expected: PASS；observer 未修改 MPD-Server 后端或业务合同。

- [ ] **Step 4: 静态边界审计**
  - `music_display.py` 无 HA service mutation、无 MPD HTTP/6600、无 raw SPP。
  - `receiver_duck.py` 只有 `media_player.volume_set` mutation。
  - 无 `turn_on/turn_off/select_source/select_sound_mode/volume_mute`。
  - 无 fixed interval poll / sleep retry / entity-registry periodic scan。
  - 无 MPD Queue/AutoPlay mutation。
  - 无 Duck 专用 volume UI 旁路 Coordinator。

- [ ] **Step 5: Review Focus 五项逐条核销**
  - late binding add/remove/duplicate。
  - observation update 不误切歌。
  - own-write 不污染 restore。
  - follow-up/successor no restore gap。
  - pending restore 0.005 difference cancels。

- [ ] **Step 6: Contract coverage 核销**
  - MUSIC-STATE
  - PROGRESS
  - TRACK
  - VOLUME-OVERLAY
  - DUCK-ENTRY
  - DUCK-GLOBAL
  - DUCK-EXTERNAL-VOLUME
  - PLAYBACK-OWNERSHIP
  - FOLLOW-UP
  - FAILURE-CLEANUP
  - PENDING-RESTORE
  - MPD-LATE-BINDING
  - RELOAD
  - PRIORITY
  - PERFORMANCE
  - NON-REGRESSION

- [ ] **Step 7: 写软件验收报告**
  - 每个门禁写 PASS/FAIL/GAP + 测试证据。
  - 需要真实 Tivoo/Denon/HA 设备观察的项标 B9 pending，不提前写 PASS。
  - 不把 mock service call 当成真实硬件状态证明。

- [ ] **Step 8: Git 边界检查**

```bash
git diff --check
git status --short
git diff --stat
```

确认没有 PCM、日志、token、HA storage、NAS 配置备份进入 Git。

- [ ] **Step 9: Commit**

```bash
git add docs/superpowers/reports/2026-12-01-tivoo-music-playback-display-acceptance.md
git commit -m "test(tivoo): record music display software acceptance"
```

**Stop after this commit.**

---

# B9：真实 HA / Tivoo / Denon 最终部署与验收

**本批目标：** B8 软件门禁通过后，才部署本功能到真实 HA/Tivoo；验证真实实体事件、Tivoo 16×16 显示、Denon 38% Duck 与一次恢复。只做必要设备动作，不反复开关功放。

**Files:**
- Update: `docs/superpowers/reports/2026-12-01-tivoo-music-playback-display-acceptance.md`
- No production secret/config copy into Git.

**Consumes:** B8 software PASS；全部 HARD ACCEPTANCE。

**Produces:** 真实部署 evidence + 最终 PASS/FAIL/GAP。

- [ ] **Step 1: 最小部署**
  - 只部署本计划新增/修改的 Tivoo custom_component 文件。
  - reload/restart 后确认 Tivoo、mpd_server、Denon entity 均可用。
  - 不修改 MPD-Server 后端、不调整 Qwen frontend tool surface。

- [ ] **Step 2: 验证 MPD late binding / reload**
  - 正常加载时 observer 找到唯一 MPD entity。
  - Tivoo reload 不产生初始化“正在播放”或音量提示。
  - 可控条件下验证 MPD integration reload/unavailable→available：音乐层 fail-closed 后按最新 snapshot 恢复，不补离线切歌提示。
  - 不为验证而制造高频 reload。

- [ ] **Step 3: 验证 playing / paused / source**
  - 非 Tivoo 语音入口启动 MPD 播放，Denon on+CBL/SAT → 唱片常驻。
  - paused → 静态 `Ⅱ`，进度固定。
  - Denon source 切出 CBL/SAT → 常驻层撤销；切回 → 按当前 MPD 状态恢复，不伪造切歌。
  - 手动改变 sound_mode 但 source 仍 CBL/SAT → 音乐显示保持。

- [ ] **Step 4: 验证 progress / track announcement**
  - 真实歌曲 position 推进时只跨 16 格更新，不每秒网络刷新。
  - 手动切歌 / AutoPlay 自然切歌各验证一次“正在播放：曲名”。
  - pause→resume 同曲不重复。
  - 语音期间发生切歌时不在语音结束后补旧 announcement。

- [ ] **Step 5: 验证全局 receiver volume overlay**
  - Denon 遥控器/App/HA 任一外部入口调一次音量 → 1.5 秒图标+整数。
  - MPD 非 playing 时仍出现。
  - 连续小范围调节 → 只保留最新值。
  - ScreenPowerGate off 时不得自动点亮。

- [ ] **Step 6: 验证 Duck 基本场景**
  - 功放稳定 on、音量约 50%：一次 confirmed wake → 一次 set 到 38% 上限；最终回复物理播完并结束会话后恢复原值。
  - 音量 <=38%：confirmed wake 不增音。
  - source 非 CBL/SAT / sound_mode 非 DIRECT 时仍执行同样 Duck 规则。
  - VAD/未确认 wake 不 Duck。
  - 不为本批验证反复 power-cycle Denon；off 场景最多做一次必要验证。

- [ ] **Step 7: 验证 local/Qwen/ACK 统一生命周期**
  - 本地 HA TTS response。
  - 本地 action acknowledgement。
  - Qwen response。
  - 三类都证明逻辑完成事件不会早于 S3 物理 playback lifecycle 恢复。
  - ready/follow-up prompt completion 不误恢复。

- [ ] **Step 8: 验证 follow-up / interruption**
  - response completed 后进入 follow-up：音量保持 duck。
  - follow-up 新 turn 不出现 restore→duck 跳变。
  - 最终 follow-up timeout/cancel 或最终回复结束只恢复一次。
  - 必要时验证一次用户打断旧 response，旧 stopped/interrupted 不立即 restore。

- [ ] **Step 9: 验证 Duck 期间用户音量意图**
  - duck 38% 后手动调高到约 60%：系统记录新目标并重新压至 38%，最终恢复 60%。
  - duck 后手动调低到约 20%：保持 20%，最终不跳回旧高音量。
  - 只各做一次，避免无意义连续大幅音量变化。

- [ ] **Step 10: 验证 pending restore**
  - 仅在可安全制造 Denon HA unavailable 而不反复开关功放的方式下执行。
  - Duck 后 unavailable、会话结束 → pending。
  - 重连仍为 observed duck 值 → one-shot restore。
  - 若现场无法安全验证“掉线期间手动改变一个真实 step”而不干扰设备，则保留为 mock PASS + MANUAL GAP，不为凑验收强行折腾硬件。

- [ ] **Step 11: unload/reload**
  - active Duck 时做一次受控 Tivoo unload/reload：当前可恢复则最多一次恢复。
  - listeners/timer/intents/ownership 清理。
  - reload 后不继承旧 pending/session，不造假 track/volume 提示。

- [ ] **Step 12: 非回归**
  - MPD Queue/AutoPlay 语义不变。
  - Denon Playback Guard、Listening Volume Router 不变。
  - Target Speaker Guard、PromptSoundPlayer、Control Center、普通 Tivoo explicit display 不被新增 intents 破坏。
  - SPP reconnect 仍由 desired display replay 恢复最新 winner。

- [ ] **Step 13: 更新最终验收报告**
  - 真实 evidence 与 mock evidence 分栏。
  - 未执行的风险场景明确 GAP，不猜 PASS。
  - 记录真实失败时只回 owning batch 修复，不扩大设计。

- [ ] **Step 14: 最终工作区检查**

```bash
git diff --check
git status --short
git diff main...HEAD --stat
```

- [ ] **Step 15: Commit final acceptance**

```bash
git add docs/superpowers/reports/2026-12-01-tivoo-music-playback-display-acceptance.md
git commit -m "docs(tivoo): record music display final acceptance"
```

**Stop after this commit. Do not merge/push unless explicitly requested.**

---

## Contract Coverage Map

| 合同范围 | Owning Batch |
|---|---|
| TMPD-C001～C014 权威/禁止边界 | 全局约束；B8/B9 static + non-regression |
| TMPD-C015～C026 联合音乐状态 | B1，B8，B9 |
| TMPD-C027～C034 进度 | B2，B8，B9 |
| TMPD-C035～C045 track announcement | B2，B8，B9 |
| TMPD-C046～C058 receiver volume overlay | B3，B8，B9 |
| TMPD-C059～C071 Duck 建立/38% 上限 | B4，B7，B9 |
| TMPD-C072～C078 外部音量意图 | B5，B8，B9 |
| TMPD-C079～C091 S3 response / follow-up / final restore | B7，B8，B9 |
| TMPD-C092～C103 pending restore | B5，B8，B9 |
| TMPD-C104～C115 Coordinator/画面/SPP | B0，B8，B9 |
| TMPD-C116～C123 startup + MPD late binding | B1，B6，B8，B9 |
| TMPD-C124～C131 unload/reload | B5，B6，B8，B9 |
| TMPD-C132～C140 fail-closed / 非目标 | 全局约束；B1/B4/B8/B9 |

## Execution Summary

```text
B0  display rendering + Coordinator intents/precedence
 ↓
B1  MusicDisplayObserver + joint state + event-driven MPD late binding
 ↓
B2  16-segment progress + one-shot track announcement
 ↓
B3  global Denon volume overlay
 ↓
B4  ReceiverVolumeDuck core + 38% cap + ownership
 ↓
B5  external volume intent + own-write discrimination + pending restore
 ↓
B6  Tivoo runtime start/close + dependency injection
 ↓
B7  confirmed wake + response/follow-up/interruption Duck lifecycle
 ↓
B8  mocked software contract acceptance + static boundary audit
 ↓
B9  real HA/Tivoo/Denon deployment + final acceptance
```

分批原则：

- **B0～B3 只做显示观察链**：先 Coordinator/画面，再 observer，再 progress/track，再全局 volume；任何一批都不控制真实 Denon。
- **B4～B5 只做 Duck 独立组件**：不接语音即可完整单测 38% 上限、外部意图和 pending restore。
- **B6 才做 runtime 生命周期**：组件已单测通过后再 start/close/inject，避免 setup/unload 与业务状态机一起调试。
- **B7 最后接语音**：只复用现有 confirmed wake、PromptSoundPlayer、response playback 和 session finalization，不重写 TTS/Qwen/local lifecycle。
- **B8 在生产前完成纯软件闭环**；B9 才允许真实部署和必要设备验收。
- 每批都有独立测试、commit 和 stop point；后续窗口可以明确说“仅完成 Bx”，不会被迫同时处理邻批。
