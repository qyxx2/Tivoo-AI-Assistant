# Denon AVR-X1200W B0 实机预检与参数冻结

**日期：** 2026-12-01（Asia/Singapore）  
**分支：** `feature/denon-avr-integration`  
**工作树：** `/home/Gold/WorkSpace/Tivoo-AI-Assistant-denon-avr-integration`  
**范围：** 仅 B0；无产品代码修改、无 HA/Qwen 生产配置部署。

## 1. 目标与约束

本次只验证设计依赖的真实 HA / Denon 行为，并冻结后续实现参数：

- 目标实体：`media_player.ke_ting_denon_avr_x1200w`
- 目标功放：Denon AVR-X1200W
- 音乐输入：`CBL/SAT`
- 声场：`DIRECT`
- 仅经 Home Assistant 标准 `media_player` services 控制
- 不直接使用 Denon Telnet/HTTP 私有协议
- 不修改 MPD-Server
- 不写入/记录 HA token、私有 URL 或其它 secret

## 2. 测试前实体事实

HA 实体的 `friendly_name` 为 `Denon AVR-X1200W`。

实体明确暴露：

- source list 中包含 `CBL/SAT`
- sound mode list 中包含 `DIRECT`
- standby 时 state 为 `off`
- on 时可读 source / sound_mode / volume_level

第一次正式探测开始时功放为 standby / `off`。测试过程中产生的临时 on/source/mode 状态均只用于 B0，最终已恢复为 `off`。

## 3. standby → on 的真实时序

正式有效测量前，先将功放置于稳定 standby。为避免测试 teardown 本身污染下一轮，每轮测试准备阶段在关机前留出稳定时间，并在关机后确认实体持续为 `off`。这些等待只属于测试准备，不进入产品设计。

三轮有效 listener-first 测量：

| 轮次 | turn_on blocking | state_changed → on | on event 先于/不晚于 service return |
|---|---:|---:|---|
| 1 | 0.041 s | 0.041 s | 是 |
| 2 | 0.429 s | 0.429 s | 是 |
| 3 | 0.429 s | 0.428 s | 是 |

结论：

1. `media_player.turn_on` 可稳定从真实 standby 唤醒 X1200W。
2. 三轮 `state_changed -> on` 上界为 **0.429 s**。
3. 三轮均出现“on event 在 service return 前或同一时刻到达”的情况，因此 **listener-first 是必要设计，不是理论防御**。
4. 不需要为 power-on waiter 引入 polling 或固定 sleep。

### 冻结值

```text
DENON_POWER_ON_TIMEOUT_SECONDS = 1.5
```

依据：实测正常上界 0.429 s，加约 1.07 s 固定余量；仍保持短、有限，不设置极端兜底。

## 4. on 后立即 source → DIRECT

每轮从稳定 standby 开机后，**不插入固定 sleep**，立即执行：

```text
select_source("CBL/SAT")
select_sound_mode("DIRECT")
```

三轮最终状态均为：

```text
state=on
source=CBL/SAT
sound_mode=DIRECT
```

实测 service blocking：

| 轮次 | select_source | select_sound_mode | off→ready awaited service path |
|---|---:|---:|---:|
| 1 | 0.403 s | 0.045 s | 0.497 s |
| 2 | 0.044 s | 0.044 s | 0.524 s |
| 3 | 0.053 s | 5.005 s | 5.552 s |

第 3 轮值得单独记录：

- `DIRECT` 对应 state_changed 大约在整条路径的 0.547 s 已出现；
- 同一次 `select_sound_mode` HA blocking service call 直到约 5.005 s 才返回；
- 因此 frontend timeout 不能只按实体状态变更速度估算，必须按调用方真实 await 时间预算。

结论：

- 刚 on 后立即切 `CBL/SAT` 稳定可用；
- 紧接着立即设 `DIRECT` 稳定可用；
- **不需要在 Guard 中加入固定 sleep**；
- source 切换后继续显式设置一次 DIRECT 的原设计保持不变。

## 5. 测试 teardown 的异常与排除

早期重复探测曾出现：

- `turn_off` 已产生 `off` event；
- 但在“刚完成 on/source/mode 后立即再次关机”的测试循环里，短时间复查又回到 `on`；
- 这导致后续一轮不再是真正的稳定 standby，因而没有资格用于冻结 power-on 上界。

独立诊断证明：

- 从稳定 `on + AUX + STEREO` 调用 `turn_off`：
  - blocking：0.149 s
  - `off` event：0.148 s
  - 8 s 后仍为 `off`
- 从该稳定 standby 再开机：
  - blocking：0.466 s
  - `on` event：0.466 s
  - source/mode 可立即成功切到 `CBL/SAT + DIRECT`

因此早期异常被判定为 **测试快速 teardown / 状态尚未稳定导致的非生产测试污染**，不作为正常路径上界，也不据此修改 Guard 架构。正式三轮数据均从已确认稳定的 `off` 开始。

## 6. Denon native relative volume

正式测量：

```text
before      = 0.450
volume_up   -> 0.455
volume_down -> 0.450
```

即单次 native relative step 在 HA `volume_level` 标尺上为：

```text
+0.005 / -0.005
```

普通 service blocking：

- `volume_up`：约 0.002 s
- `volume_down`：约 0.002 s

前一轮独立事件测量中，volume state_changed 约 0.068–0.069 s 到达。

本次远程探测无法可靠记录现场主观听感，因此不伪造听感结论；客观步进已经证明 native relative service 工作正常。设计仍保持 **Denon relative volume 只调用 `volume_up` / `volume_down`，不自行换算百分比**。

## 7. MCP timeout 冻结

### Playback 类 Tools

Denon prepare 的最慢正常 **awaited service path** 为 **5.552 s**。现有 Qwen Frontend MCP 相关工具策略基线为 `timeoutMs=10000`。

B0 冻结 B9 使用：

```text
playback MCP timeoutMs = 12000
```

适用：

- `mpd_server__play_song`
- `mpd_server__play_collection`
- `mpd_server__random_library_play`
- `media_player__HassMediaNext`
- `media_player__HassMediaPrevious`
- `media_player__HassMediaUnpause`

理由：

- 覆盖本次 5.552 s Denon 最慢正常 blocking 路径；
- 给后续 MPD mutation / MCP transport 留有限余量；
- 仍是短而有限的 12 s，不引入超长 fallback timeout；
- B9 仍需用完整真实 tool chain 验证该冻结值，没有通过真实验收时不得继续放大为无界等待。

### Listening-volume Tools

B0 冻结：

```text
listening-volume MCP timeoutMs = 2000
```

理由：

- Denon native volume service blocking 约 0.002 s；
- volume state_changed 约 0.07 s；
- 2 s 已包含明显 transport/HA scheduling 余量；
- 不沿用 12 s playback timeout。

## 8. 合同核销

| 合同 | B0 结果 |
|---|---|
| DAVR-C129 standby 后 turn_on 稳定唤醒 | PASS，3/3 |
| DAVR-C130 turn_on→on 典型/上界 | PASS，上界 0.429 s |
| DAVR-C131 on 后立即 select_source(CBL/SAT) | PASS，3/3 |
| DAVR-C132 source 后立即 select_sound_mode(DIRECT) | PASS，3/3 |
| DAVR-C133 blocking 与 state_changed 时序 | PASS；on event 可先于 service return，mode blocking 可显著晚于状态变化 |
| DAVR-C134 native volume_up/down 步进 | PASS，HA 标尺 ±0.005；主观听感未远程伪造 |
| DAVR-C136 MCP timeout 实测基础 | PASS；playback 12 s，volume 2 s |
| DAVR-C135 新 Tool 注册/逐工具 enabled | 非 B0 本批 owning scope，按计划留给 B9 实际部署时验证 |

## 9. B0 结论

B0 未发现阻塞 B1 的核心接口缺口：

- Denon HA entity 真实存在且型号正确；
- turn_on 可稳定工作；
- listener-first 有真实必要性；
- on 后无需固定 delay 即可 source → DIRECT；
- `CBL/SAT` 与 `DIRECT` 均真实可用；
- native relative volume 工作正常；
- timeout 已冻结为有限值。

后续 B1 可按现有设计继续，不需要切换到红外、Denon 私有协议、模型侧状态机或其它替代架构。
