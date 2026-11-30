# MPD-Server / HA / Tivoo / Qwen Integration Acceptance

- Actual execution date: 2026-11-30
- Branch: `feature/mpd-server-ha-integration`
- B10 baseline: `cb56c4469b8e0bb4a24e879020a1754e470484e6`
- B10 evidence-driven fix: `661dd9f` (`fix(mpd-server): tighten qwen music tool contracts`)
- Scope: B10 only; no MPD-Server repository changes.
- Verdict: **B10 execution COMPLETE; automated acceptance PASS with documented GAPs. Full human voice acceptance is still GAP.**


## 1. Final runtime state

At the final checkpoint, `homeassistant`, `mpd-server`, and `qwen-audio-agent` were all running. Qwen reported `status=ready`, Frontend MCP healthy, and 51 discovered HA tools.

The deployed HA files matched the branch exactly:

- `llm.py`: local = NAS = `020df8d4239d5318b2570dd6b7a73891ddbcab91830b95b46857533c2ccf3e04`
- `services.py`: local = NAS = `ce34e6b4652b9950bdf834f383008fdfa3473d3984ed4f59fc3cdf00fc790e70`

A temporary B10 experiment that taught the Qwen MCP layer to allow same-signature repeated tools was **not retained**. It was outside the B1-B6 owning-file boundary and did not solve the model's recursive conditional semantics. Production was restored to the B9 policy: `maxCallsPerTurn=2`, no `repeatHandling` exception, no extra client mount.


## 2. Evidence-driven B10 small fix

Real Qwen text diagnostics exposed two model-routing problems:

1. A music lookup could choose generic `web_search` instead of the authoritative MPD library.
2. During conditional skip experiments, the model could try to replace standard next/previous semantics with MPD song/collection selection.

The B10 fix only changed the B5-owned MPD Tool descriptions and their contract test. The descriptions now state that MPD search is the authoritative playable-library search, generic web search must not substitute for it, user search phrases should be preserved, and conditional next/previous/skip must use standard `media_player` controls rather than inventing replacement songs or collections.

No search algorithm was broadened. A temporary token-intersection fallback was tested, then removed after contract review showed it would violate MSHA-C47/C78 exact canonical-search semantics.


## 3. Automated acceptance

| Check | Result | Evidence |
| --- | --- | --- |
| HA MPD integration suite | PASS | 124 passed |
| Required Tivoo regressions | PASS | 117 passed |
| Control Center Qwen observation | PASS | 23 passed; Tool result/timing aggregation remains bounded |
| Qwen startup MCP gate | PASS | 3 passed |
| Ruff / formatting on changed files | PASS | clean |
| Direct MCP smoke | PASS | playback context and search callable through Qwen's HA MCP catalog |
| Real library search | PASS | `周杰伦` returned true `total=43` and real ALBUM/ARTIST identities |
| Artist scoped random | PASS | `周杰伦` ARTIST source_id produced the same 40-song set with randomized order; did not call full-library random |
| Full-library random after scoped queue | PASS | created a new TRACK context; old scoped pending items were no longer active; active queue was 1 MANUAL + 5 AUTOPLAY |
| Album scoped random | PASS | final canonical run `搜索床边故事 → 随机播放这张专辑` used the real ALBUM source_id and produced exactly the 5 album songs in randomized order |
| Full artist play | PASS | `播放周杰伦全部歌曲` self-corrected to search for the real ARTIST source_id and produced 40 MANUAL songs |
| Read-only context questions | PASS (text diagnostic) | current / next / remaining questions used authoritative playback context; a fresh session re-read state |
| Search result zero | PASS fail-closed | `晴天 现场版` returned no match and did not invent/play a song |
| Stale target conflict | PASS (deterministic acceptance fixture) | one stale seek request only; conflict refreshes to new occurrence and does not replay the old seek |
| MPD-Server unavailable | PASS | `search_music` returned explicit `TRANSPORT_ERROR`; no fake success |
| Recovery | PASS | after restart, the same direct MCP search recovered and again returned `周杰伦 total=43` |
| 6600 fallback audit | PASS | while MPD-Server API was unavailable, HA/Qwen had zero ESTABLISHED connections whose remote port was 6600 |

## 4. Qwen text-path findings

### Scoped artist random

The sequence `搜索周杰伦的歌 → 随机吧` called `search_music` and then `play_collection` with the real ARTIST identity `49da07fb-cac1-5a0f-8ff8-afa955529be2`. The resulting MANUAL queue contained the full 40-song artist set in a different order. It did not degrade into `random_library_play`.

### Full-library random

With an existing scoped artist queue, `随机播放` called `random_library_play`. The playback context changed to a new TRACK context, prior scoped pending items were cleared from the active context, and AutoPlay remained the MPD-Server-owned continuation mechanism.

### Album random

The final post-rollback run used `搜索床边故事`, which returned five real matches and the ALBUM identity `66b2c00a-aff4-4de7-b5b1-64bf72074b88`. The follow-up `随机播放这张专辑` called only `play_collection(source_type=ALBUM, source_id=..., randomize=true)`; the final MANUAL queue was exactly the five album songs.

### Full artist play

`播放周杰伦全部歌曲` first attempted an invalid ARTIST collection request with a text query; that call failed without mutation. In the same bounded turn the model then called `search_music("周杰伦")`, obtained the real ARTIST source_id, and successfully called `play_collection`. Final MANUAL queue count: 40.

### Search phrase behavior

The Tool-description fix reliably moved observed music lookup samples away from generic `web_search` and onto local `mpd_server__search_music`. A remaining model-level GAP exists: Qwen can sometimes rewrite a literal Chinese phrase such as `周杰伦的床边故事` into web-style keywords `周杰伦 床边故事`. The HA service intentionally does **not** compensate for that rewrite because MSHA-C47/C78 require exact MPD-Server canonical search semantics. The final album acceptance therefore used the canonical phrase `床边故事`.

### Conditional next

Final production-policy diagnostic for `下一首如果还是周杰伦就再跳一个`:

1. `get_playback_context` succeeded.
2. `HassMediaNext` succeeded and the real MPD song advanced by one.
3. The required second `get_playback_context` was rejected by the existing Qwen Gateway duplicate-signature guard with `repeated_tool_call`.
4. The response was suppressed and no final assistant transcript was produced.

This is a **functional GAP** for matrix case 13. It is bounded and fail-closed: only one real next occurred, there was no model-owned Queue mirror and no unbounded loop. Increasing repeat limits was experimentally rejected because the model then kept recursively checking/skipping rather than respecting “one extra skip”. No Qwen runtime change from that experiment remains deployed.


## 5. Manual voice matrix

No human far-field speech was supplied during this B10 session. Per the plan, automated text or unit-test evidence cannot be promoted to a MANUAL PASS.

| # | Voice case | Manual verdict | Automated evidence |
| ---: | --- | --- | --- |
| 1 | 下一首 | GAP — MANUAL not run | local quick matcher/service tests PASS |
| 2 | 上一首 | GAP — MANUAL not run | local quick matcher/service tests PASS |
| 3 | 暂停 | GAP — MANUAL not run | local quick matcher/service tests PASS |
| 4 | 继续播放 | GAP — MANUAL not run | local quick matcher/service tests PASS |
| 5 | 现在播放什么？ | GAP — MANUAL not run | Qwen text diagnostic used `get_playback_context` |
| 6 | 下一首是什么？ | GAP — MANUAL not run | fresh text session used `get_playback_context` |
| 7 | 后面还剩几首？ | GAP — MANUAL not run | fresh text session used `get_playback_context` |
| 8 | 搜索晴天 → 现场版 | GAP — MANUAL not run; current library lacks the requested live version | text path searched `晴天` (one match), then `晴天 现场版` (zero match) and did not play |
| 9 | 搜索周杰伦的歌 → 随机吧 | GAP — MANUAL not run | text path PASS; ARTIST scoped random, 40-song set |
| 10 | 随机播放 | GAP — MANUAL not run | text path PASS; new TRACK context, old scoped pending cleared |
| 11 | 随机播放这张专辑 | GAP — MANUAL not run | text path PASS; exact five-song ALBUM set |
| 12 | 播放周杰伦全部歌曲 | GAP — MANUAL not run | text path PASS; 40-song ARTIST collection |
| 13 | 下一首如果还是周杰伦就再跳一个 | GAP — MANUAL not run and known functional GAP | text diagnostic stops at second context read due `repeated_tool_call` |

## 6. Failure and non-regression matrix

- **MPD-Server unavailable:** PASS. Music Tool returns an explicit transport-layer failure; no 6600 direct fallback.
- **Recovery:** PASS. MPD API recovered, then the same MCP search returned normal authoritative data.
- **search total=0:** PASS fail-closed. No guessed ID and no playback mutation.
- **artist/album identity:** PASS for exercised paths. Playback uses real source_id values returned by MPD search; invalid text-as-ID usage fails before mutation.
- **stale target/conflict:** PASS in the deterministic HA acceptance fixture. The old seek is not replayed onto the new occurrence.
- **Guard/local STT/Qwen TTS/follow-up/display/Control Center:** required regression set PASS; no B10 regression observed.
- **Qwen single-turn bound:** PASS for safety. Current policy remains finite. Conditional case 13 cannot complete under it and is explicitly recorded as GAP rather than weakening the bound.


## 7. Contract static audit

- **No direct MPD/6600 client:** PASS. Source audit found no `MPDClient`, python-mpd client, or direct 6600 client in the HA/Tivoo/Qwen implementation paths.
- **Three playback semantics remain distinct:** PASS.
  - selected song: `/api/playback/songs/{song_id}/play`
  - forced fresh TRACK context: `/api/playback/tracks/{song_id}/play`
  - collection playback: `/api/playback/collections/play`
- **Bounded LLM data surface:** PASS. Search returns true total + bounded preview/group identity; group `song_ids` are not exposed to the model.
- **Local quick matcher scope:** PASS. Only exact next/previous/pause/play phrases are mapped locally; random/search/semantic questions remain rejected to fallback.
- **Diff hygiene:** PASS. `git diff --check` clean; no token, NAS backup, packet capture, PCM, cache, or diagnostic artifact is tracked.


## 8. Verification commands and results

```text
./scripts/test-ha.sh tests/homeassistant/custom_components/mpd_server -q
  124 passed

./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_mpd_quick_route.py   tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py   tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py -q
  117 passed

./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_qwen.py -q
  23 passed

node --test deploy/nas/qwen/tests/wait-ha-mcp.test.mjs
  3 passed

focused stale-target acceptance
  1 passed

ruff check / ruff format --check
  PASS
```


## 9. Final acceptance decision

B10 itself is complete: automated acceptance, fault injection, static audit, evidence-driven B5 small fix, deployment verification, and final reporting were performed.

The branch must **not** be described as fully human-voice accepted yet. Two material acceptance gaps remain:

1. all 13 far-field MANUAL cases still require real human speech;
2. conditional case 13 is a known functional GAP under the current Qwen duplicate-call policy and does not produce a final response after the first successful next.

A smaller model-quality GAP also remains around occasional query keyword rewriting. The HA service deliberately preserves exact canonical MPD search semantics instead of hiding that model behavior.

No further feature expansion is performed in B10. Future changes should be driven by these recorded gaps rather than by weakening the existing bounded-call or authoritative-state contracts.
