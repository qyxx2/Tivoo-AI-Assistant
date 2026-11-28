# Wake-Anchored Target Activity Guard V1 Acceptance — 2026-11-28

## Result

- **ENGINEERING: PASS**
- **CALIBRATION: SKIP**
- Branch under acceptance: `feature/target-speaker-guard-v1`
- Acceptance source revision before this closeout: `224e680`
- Scope: B16 only. No B17/follow-up feature work was started.

B16 closes the first engineering version on real S3 + NAS + Home Assistant without requiring the deferred two-human + TV acoustic matrix. No human speaker was available during this session, so no real acoustic threshold tuning, cross-speaker negative test, or target-last-speech seal-latency claim is made.

## Final production state

### ESP32-S3

- Verified board: ESP32-S3 rev 0.2, 8 MiB PSRAM, MAC ending `82:e0`; current serial device was positively identified as `/dev/ttyACM2` before write.
- ESP-IDF: 6.1 locked build.
- App image: `2643088 B`.
- App SHA256: `0c70256622de60a6700b973fbb0e426033a1f8b2c77e0ca483c275dc82466fea`.
- Firmware version embedded in build: `0.1.0+224e680`.
- App write address: `0x10000`; NVS/model/partition data were not rewritten.
- esptool reported `Hash of data verified`.
- Pre-B16 full 8 MiB app-partition backup SHA256:
  `be05e7b3d449ae6a1d16bfb6f628155d5f6e2ac5f0876024d5d80ac96027885d`.
- The flashed image contains the negotiated capability `wake_reference_v1`.

Boot evidence after the write:

- Wi-Fi obtained `192.168.3.40`, matching the HA Tivoo config entry.
- ESP-SR AFE version: `2MIC_V251128`.
- Input: 2 microphone channels + 1 playback reference, 16 kHz.
- Effective pipeline: `AEC(SR_HIGH_PERF, NLP_OFF) -> SE(BSS) -> VAD(vadnet1_medium) -> WakeNet(wn9_hiwalle_tts2)`.
- Feed geometry: `1024 x4`; fetch: `512 x1`.
- PSRAM physical: 8 MiB; boot free ~6.84 MiB.
- No fatal/reset loop was observed.

### Home Assistant

- HA container: 2026.11.0.
- Production `custom_components/tivoo` was replaced with the current branch integration after staging + `compileall`.
- Critical deployed file hashes matched the ccc checkout after restart, including:
  - `assist_satellite.py`
  - `diagnostics.py`
  - `transport.py`
  - `target_speaker/runtime.py`
  - Control Center frontend
- Previous production integration is retained at:
  `/volume1/docker/homeassistant/config/custom_components/tivoo.pre-b16-224e680`.
- HA Tivoo config entry points at `192.168.3.40`.
- HA can connect from the production container to S3 ports 7777 and 7778.
- Selected Wyoming device-endpoint STT service is `172.23.0.2:10401`.

### Sherpa / target activity

Final deployment is no longer the temporary source-overlay form used while diagnosing the NAS image-pull limitation.

- Final image: `ghcr.io/qyxx2/tivoo-sherpa-wyoming:b16-224e680`.
- Local NAS image ID:
  `sha256:7f7ce83740d8392e65f5384f6e385edcc60d16c9a966af3d0319b311be8f2d1c`.
- Image was built on the NAS from the already-present known base image plus current `services/sherpa_wyoming` source; no external pull was required.
- Repository compose was synced to production and now exposes both 10400 and 10401 and mounts the speaker model read-only.
- Container is `healthy`.
- Production import checks for `sherpa_wyoming.run` and `providers.target_activity` pass.
- Runtime log confirms `model_loaded model=target_activity provider=cpu`.

Pinned model:

- `speaker/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`
- SHA256: `e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25`
- Production hash exactly matches B8.

Rollback assets retained:

- pre-B16 Sherpa `.env`
- pre-B16 compose file
- previous published/base image remains local
- HA pre-B16 integration
- S3 pre-B16 8 MiB app-partition readback

## Automated verification

Final valid test invocations used each repository's intended environment.

| Area | Final result |
|---|---:|
| ESP32 full host suite | **170 passed**, 38 warnings |
| Sherpa full suite | **169 passed**, 1 warning |
| HA Tivoo full suite | **889 passed**, 208 warnings |
| HA target/fault/stress focused set | **50 passed**, 5 warnings |
| Sherpa target/runtime/server focused set | **28 passed**, 1 warning |
| S3 ESP-IDF 6.1 locked build | **PASS** |
| HA production compile/import | **PASS** |
| Sherpa production import | **PASS** |
| frontend `node --check` | **PASS** |
| changed Python Ruff check | **PASS** |
| `git diff --check` | **PASS** |

Two inherited test-fixture gaps were fixed during B16 closeout, without production behavior changes:

1. `test_diagnostics.py` had not added already-shipped `TYPE_WAKE_REFERENCE=0x29` to its expected P6 message set.
2. `p68_prompt_adapter_host.c` had not added fake diagnostics boundaries introduced when `s3_local_turn.c` gained wake-reference calls.

The diagnostics disconnect/replay case that failed once in the first broad ESP32 run passed independently and in the final 170-test full rerun; it was treated as the existing timing-sensitive test rather than a production defect.

## Engineering smoke

### Production target provider

A live smoke was run **from the production HA container** to its actual selected service address `172.23.0.2:10401`, using the production `TargetActivityClient`:

- anchor status: `ready`
- model ID: pinned CAMPPlus model
- model hash: exact pinned SHA above
- same-source synthetic window decision: `target`
- score: `0.9251077321`

A 25-window production benchmark through the same HA client path produced:

- anchor wall time: **86.01 ms**
- target inference wall p50: **113.43 ms**
- p95: **121.05 ms**
- max: **126.36 ms**
- all 25 decisions: `target`
- score range: `0.925108 .. 0.925108`

The synthetic signal is only an engineering transport/inference smoke. It is **not** counted as human-speaker calibration evidence.

### Reference / assembler / scheduler / EOF path

The complete engineering path is covered by the final green suites:

- S3 wake-reference ring/snapshot and snapshot geometry.
- TVIO `wake_reference_v1` capability and 0x29 bounded background transport.
- HA fragment codec/assembler and stale/supersede isolation.
- live production target backend connectivity and inference.
- bounded scheduler freshness/degraded behavior.
- runtime anchor/session lifecycle.
- `server_target` normal EOF, tail clamping, late-device-message and endpoint-race behavior.

Reference engineering bounds are unchanged:

- ring capacity: **32,000 samples = 64,000 PCM bytes**
- TVIO message maximum: **4096 bytes**
- wake-reference header: **60 bytes**
- maximum PCM per fragment: **4036 bytes**
- a maximum 64,000-byte snapshot therefore needs at most **16 fragments**

No physical WakeNet event was deliberately generated during this B16 session, so real S3→HA reference transport latency and a real fragment count are not claimed. That missing physical acoustic sample belongs to the calibration/smoke item and does not invalidate the engineering contracts already exercised by exact firmware + cross-language tests + live backend.

### Quiet command path

The existing device-endpoint STT path remains authoritative and does not await Guard classification. Guard PCM observation is side-tap/non-owning, and B13 no-target termination remains disabled. Full HA local-session/local-first/Qwen/Control Center regressions passed.

A new human-spoken quiet-command total latency was not measured because no human was available. The engineering requirement is satisfied by the non-blocking ownership contract and regression tests; no fabricated latency number is recorded.

## S3 steady-state acceptance

After flashing the B16 image, a no-reset serial observation captured 7 AFE telemetry reports over about **60.17 s**.

First comparable telemetry:

- feed 939
- fetch 1877
- feed_errors 0
- fetch_errors 0
- rx_gaps 1
- resets 0
- ISR overruns 41
- missed_eof 0
- capture_overruns 0

Last comparable telemetry:

- feed 1879
- fetch 3757
- feed_errors 0
- fetch_errors 0
- rx_gaps 1
- resets 0
- ISR overruns 41
- missed_eof 0
- capture_overruns 0

Therefore:

- feed/fetch continued to advance.
- `rx_gaps=1` and `overruns=41` are startup accumulators and did **not** increase.
- no sustained AFE overrun was introduced.
- `capture_overruns`, reset, missed EOF, feed error and fetch error all remained zero.
- observed `internal_min=25156`, `internal_largest=16384`, `dma_largest=16384`, PSRAM free ~6.83 MiB.
- UART bridge telemetry also remained at zero decode/overflow/heartbeat/sequence errors during this observation.

This matches the established normal-firmware baseline where startup ISR overruns in the ~40 range are accepted only when they stay flat.

## Fault / stress / race behavior

Final automated coverage verifies fail-open or bounded behavior for:

- target backend unavailable.
- target model unavailable.
- connection loss / malformed response.
- target queue full / overload.
- stale inference result.
- persistent uncertain result.
- supersede/unload/cancellation.
- bounded worker pending work.
- PCM ingress queue saturation.
- late old-session PCM.
- late device endpoint signals.
- server-target vs device-target endpoint race.
- stop-send failure / best-effort stop semantics.
- follow-up anchor reuse and stale prior-generation isolation.

No blocking regression was found.

## Non-regression and privacy

The 889-test Tivoo suite covers the current local-intent, Qwen bridge, TTS/audio, display/Control Center, follow-up and transport surfaces together with the new Guard path. Production HA and Sherpa both import cleanly after restart.

B13 remains disabled:

- production setup does not bind a no-target callback.
- `TargetSpeakerGuardRuntime.on_no_target` defaults to `None`.
- no `no_target_enabled` behavior was enabled during B16.

Privacy boundary remains intact:

- wake PCM and speaker embeddings are session-scoped/in-memory.
- provider clears anchor embedding on close/degrade.
- Control Center stores bounded Guard summaries, not raw PCM or embedding.
- regression test explicitly asserts that serialized Guard telemetry does not contain `embedding`.
- no new production persistence path for PCM/embedding was added.

## Calibration status

**CALIBRATION-SKIP**

No second human and no controlled human+TV sample set was available. Therefore B16 does not claim:

- human target true-positive rate.
- cross-speaker false-target rate.
- distance/position matrix.
- TV speech negative distribution.
- real target-last-speech → server seal latency.
- real quiet-command end-to-end latency under the new Guard.

No threshold/profile/grace/tail values were tuned in B16. There was also no observed real leading-TV contamination case, so C087 follow-up/rewind work was not started.

## Deployment incident during acceptance

The first attempt to use a source bind overlay produced an empty NAS overlay directory and the temporary Sherpa container restarted with `No module named sherpa_wyoming.run`. It was immediately rolled back to the previous healthy compose, the transfer path was corrected and SHA-verified, and the final deployment was subsequently replaced by the local immutable B16 image described above.

The final production container has **no source overlay mount** and is healthy. This incident therefore serves as rollback-path evidence rather than an accepted degraded state.

## Closeout

All B16 blocking engineering gates are satisfied with real production deployment, exact model fingerprint, final full regression suites, live production target inference, bounded fault/race tests, and >60 s S3 steady telemetry.

Final classification:

- **ENGINEERING PASS**
- **CALIBRATION SKIP**

Future acoustic problems, if observed in normal use, should be handled as problem-driven calibration/fix work rather than by pre-emptive B16 tuning.
