# MPD-Server × Qwen MCP B9 部署与非语音验收

日期：2026-11-30
分支：`feature/mpd-server-ha-integration`
范围：仅 B9；Qwen Frontend MCP production allowlist、cold-start gate、direct Tool 非语音真测。未进入 B10。

## 结论

**B9 PASS。**

生产 Qwen Frontend MCP allowlist 在原 46 项基础上只追加 5 个 MPD-Server Tool，变为 51 项；旧项未删除、未使用 wildcard。Qwen 冷启动先由 `wait-ha-mcp` 看到真实 HA 目录 `59 discovered / 51 required` 后才启动 Gateway。运行态 health 为 `ready`，Frontend MCP `ok=true / initialized=true / tools=51`，`homeassistant` server 为 `ready / tools=51`。

五个工具均通过真实 Qwen `FrontendMcpClient` 发现，模型目录名称无碰撞；读、普通写、collection 和 full-library random 的 direct Tool 路径均已使用真实 NAS HA/MPD-Server 验证。最关键的 full-library random 验证证明旧 scoped pending 被清除并建立新的 TRACK context，没有把 415 首可用曲库整体 materialize 到 Queue。

## 1. Preflight 与备份

真实 Qwen：

- image：`local/qwen-audio-agent:2.1.0`
- image id：`sha256:4a64b7fee162d368a65aba63af61e3d61c9ddb23c14a24a0cdd9a3954fcf5faf`
- package version：`2.1.0`
- config mount：`/volume1/docker/qwen-audio-agent/config -> /root/.config/qwaudio`
- startup gate：`qwen-entrypoint.sh -> wait-ha-mcp.mjs -> qwenaudio gateway --lan`

B9 修改前 `frontend-mcp.json`：

- version：1
- homeassistant enabled：true
- allowlist：46 项，46 项 enabled
- 现有策略：`timeoutMs=10000`、`maxResultBytes=32768`、`maxCallsPerTurn=2`

部署前备份：

`/volume1/docker/qwen-audio-agent/backups/mpd-b9-20261130T000249`

备份包含 `frontend-mcp.json`、受限权限 `config.env` 和 `SHA256SUMS`。本报告和命令输出均未记录 Token、Authorization 值或其它 secret。

## 2. 锁定来源 / patch hash 门禁

B8.7 保存的原始 Qwen 2.1.0 文件与仓库锁定 hash 完全一致：

| 文件 | original SHA256 |
|---|---|
| `frontend-mcp-config.mjs` | `361c6bd6afbd73aeb3519991227e7b2688b65004465788095545d3635d0965da` |
| `realtime-presentation-runtime.mjs` | `0f71e77fcd14081ae2cf427f2bd60e5a183aa5a49381a9e57460a1dd8b06bea3` |
| `gateway-events.mjs` | `66b445a3de2fa11f755ff2fee648c7cad5becbe4ed9415111e11f2748451a190` |
| `gateway-client-protocol.mjs` | `e321750cad098d90e6129ea8355b1cd93f9bdaec076fcaab457edd1858ba8b1d` |

B8.7 保存的 patched staged copy 与当前容器运行文件逐字节 hash 一致：

| 文件 | deployed SHA256 |
|---|---|
| `frontend-mcp-config.mjs` | `a734d2abd525b8205177acdfdbc92365a151c9babeb255528c93a786a3e9dfc5` |
| `realtime-presentation-runtime.mjs` | `1f7e8ec9d253ceaacc81b73b8becfbc06685e5dcc9e5418787b5ee6c7fe7b28b` |
| `gateway-events.mjs` | `c6ecf314700b474abcaf2e78d235f618e99b3493fc729e4e92671f23985650f7` |
| `gateway-client-protocol.mjs` | `fba6286d46ba3201d6516002a3d54c81043779e9196549ed3c42d1f54cb7a828` |

因此 private-HTTP 和 terminal-status patch 均在锁定来源上，未使用 fuzz 或猜测式重打补丁。

## 3. HA tools/list 预检

真实 `POST /api/mcp/assist -> tools/list`：

- HTTP 200
- 总目录：59
- 下列 raw name 均恰好出现 1 次：
  - `mpd_server__get_playback_context`
  - `mpd_server__search_music`
  - `mpd_server__play_song`
  - `mpd_server__play_collection`
  - `mpd_server__random_library_play`

无 missing、无 duplicate/collision。

## 4. Production allowlist

只新增上述 5 项，全部沿用现有 production policy：

```text
enabled=true
timeoutMs=10000
maxResultBytes=32768
maxCallsPerTurn=2
```

修改后 51 项全部 enabled；原 46 项均保留。新 `frontend-mcp.json` SHA256：

`9d2a6292e0ee5e7d748a8a82fa20a8517e05932edf1cb000cef34b04e751b8a9`

未删除 allowlist，未增加 wildcard，未提高 per-turn 上限。

## 5. Cold-start gate

重启 `qwen-audio-agent` 后启动日志按顺序出现：

```text
HA MCP ready: 59 discovered, 51 required
gateway.ready
frontend_mcp.connected {"server":"homeassistant","transport":"streamable-http","tools":51}
```

带现有 Gateway 认证读取真实 `/api/health`：

- `ok=true`
- `status=ready`
- `frontendMcp.ok=true`
- `frontendMcp.initialized=true`
- `frontendMcp.tools=51`
- `homeassistant.enabled=true`
- `homeassistant.status=ready`
- `homeassistant.tools=51`

本地 `wait-ha-mcp` 定向测试：3 passed / 0 failed。

最初一版验收脚本未携带 Gateway health Bearer，且误把 `frontendMcp.servers` 当对象而不是数组，导致脚本自身退出 1；检查真实响应和启动日志后确认这是 verifier 假设错误，不是 Qwen 启动失败，未修改产品代码。

## 6. 模型工具目录

使用运行容器中的真实 `normalizeFrontendMcpConfiguration + FrontendMcpClient` 初始化生产配置，health 为 `ok / initialized / tools=51`。

模型目录精确出现：

- `mcp__homeassistant__mpd_server__get_playback_context`
- `mcp__homeassistant__mpd_server__search_music`
- `mcp__homeassistant__mpd_server__play_song`
- `mcp__homeassistant__mpd_server__play_collection`
- `mcp__homeassistant__mpd_server__random_library_play`

5/5，名称无碰撞；每项 policy 均为 10 s / 32 KiB / 2 calls。

## 7. Direct Tool：读路径

### get_playback_context

Qwen direct Tool 返回：

- current：`e99a76f3-5e8c-48f5-9615-48bee1f09906` / 告白气球
- previous：`a96f2de9-761f-4de9-821e-76ace2993270` / 不该
- next：`f35fdfc1-8821-453d-84f6-33725401a4a2` / Letting Go (Live版)
- queue_count：10
- remaining：5

独立读取真实 MPD-Server `GET /api/state` 得到相同 current / previous / next，`queue_count=10`、`remaining=5`，完全一致。

### search_music

Qwen direct Tool：`query=周杰伦, preview_limit=5`。

- Tool `total=43`
- MPD canonical search song count：43
- preview：5
- `has_more=true`
- result 仅含 `query/total/preview/has_more/groups`
- 不含完整 `queue`、`library` 或 `song_ids`

真实 group identity 包括：

- ALBUM `66b2c00a-aff4-4de7-b5b1-64bf72074b88`：周杰伦的床边故事，5 首
- ARTIST `49da07fb-cac1-5a0f-8ff8-afa955529be2`：周杰伦，40 首

后续写调用只使用本次真实 Tool 返回的 ID。

## 8. Direct Tool：普通写路径

### play_song

使用 search 返回的真实 `song_id=259b28e6-d25d-4820-bd0b-9874b0370140`（七里香），Qwen direct Tool 只调用一次。

结果 `status=accepted`；随后真实 `/api/state` 第一次检查即确认：

- current song_id 与请求一致
- `state=PLAYING`
- `sync_status=CONFIRMED`
- `control_target=true`

### play_collection

使用 search 返回的真实 ALBUM source_id：

`66b2c00a-aff4-4de7-b5b1-64bf72074b88`

调用 `play_collection(ALBUM, randomize=false)` 一次。MPD collection builder 返回 5 个有序 song_id；实际 Queue 中：

- position 0～4 均为同一个新 playback context 的 MANUAL 项
- 顺序与 collection builder 完全一致
- position 5 以后才是 MPD-Server 既有 AUTOPLAY refill

新 scoped context：

`15c65f14-5b17-4193-8229-f60cfcd4582e`

说明完整 album scope 被保留，AutoPlay 未替代 collection。

## 9. Direct Tool：random-library 关键真测

在上述专辑 context 仍有 4 个 MANUAL pending 时记录旧 pending：

- `614f89a9-ab0f-424b-a4ee-a7e058a2c98b`
- `a96f2de9-761f-4de9-821e-76ace2993270`
- `e99a76f3-5e8c-48f5-9615-48bee1f09906`
- `9df62d21-1cc2-45bf-a70d-0f6064ed267c`

随后 Qwen direct `random_library_play` **只调用一次**：

- selected song：`541ab2f2-80d7-4ab5-8830-51ee459229ad`（千古）
- 新 playback context：`88e74136-d271-551b-8be1-c1e981a00bdc`
- 旧 playback context：`15c65f14-5b17-4193-8229-f60cfcd4582e`

真实 active Queue：

- position 0：随机选中的歌曲，`source=MANUAL`
- position 1～5：5 个 `source=AUTOPLAY`
- active 6 项全部属于新 context
- 旧 context active count：0
- 新 context MANUAL count：1
- 新 context AUTOPLAY count：5
- AVAILABLE library：415 首
- active queue：6 首

因此：

1. 新 TRACK context 已建立；
2. 旧 scoped MANUAL pending 已清除，不会继续成为 next；
3. 只有一个随机起点被人工建立，后续由既有 AutoPlay 接管；
4. 415 首曲库没有被整体随机 materialize 到 Queue。

## 10. Bounded policy / read-write-read

5 个新增 Tool 均保持 `maxCallsPerTurn=2`。真实流程已经完成：

`get_playback_context -> mutation -> get_playback_context`

最终 read-after-write 看到随机起点“千古”为 current，next 为新的 AUTOPLAY 歌曲；无需扩大为无界 tool loop。复杂条件控制仍可按合同在每步 mutation 后重新读权威状态，并受现有 per-tool 上限约束。

## 11. 范围确认

本批未修改：

- HA `custom_components/mpd_server` production code
- MPD-Server code / DB schema
- Tivoo / ESP32-S3 / Classic firmware
- Qwen Prompt、模型参数或语音链路
- AutoPlay 实现与阈值

本批没有真人语音测试；该项属于 B10。B9 在此停止。
