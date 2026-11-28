# Target Speaker Guard V1 — B9 Target Activity Provider

Date: 2026-11-28
Branch: `feature/target-speaker-guard-v1`
Scope: Batch 9 only
Result: **PASS**

## 1. Implemented boundary

B9 adds an optional, connection-local target-activity extension to the existing NAS
`sherpa_wyoming` service. It does not add a second Wyoming provider to HA and does
not change the advertised legacy KWS/ASR/TTS or device-ASR contracts.

The internal device-port extension uses:

- `tivoo.target_anchor` -> `tivoo.target_anchor_ready`;
- `tivoo.target_window` -> `tivoo.target_decision`;
- one ephemeral wake anchor per Wyoming connection;
- exact request session/byte offsets in every window decision;
- an independent `BoundedExecutor(max_workers=1, max_pending=1)` for target work.

Embedding vectors and reference PCM are never returned by the extension or written
to normal logs/persistent profile storage.

## 2. Optional model / fail-open behavior

The pinned runtime asset is:

`speaker/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`

Required SHA-256:

`e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25`

B9 rechecked both the current k2-fsa release `checksum.txt` and GitHub Release
asset metadata. The live asset is 28,281,139 bytes and carries the same digest.
A same-named mirror with another digest is not accepted as a substitute.

If `TARGET_ACTIVITY_MODEL` is unset, missing, hash-invalid, or cannot be loaded,
only target activity becomes unavailable. Core KWS/STT/TTS still load normally.

The NAS compose file now mounts `/models/speaker`, and the existing model
preparation script downloads the pinned CAMPPlus asset when absent and verifies it
through `MODEL_SHA256SUMS`. Existing invalid files are still never overwritten.

## 3. B8 bootstrap decision rule

The provider uses the B8 engineering bootstrap geometry:

- anchor pre-margin: 100 ms;
- anchor post-margin: 200 ms;
- analysis window: 1000 ms;
- analysis step: 250 ms;
- target threshold: 0.45;
- non-target threshold: 0.20;
- score between those thresholds: `uncertain`;
- extractor: sherpa-onnx CAMPPlus, CPU provider, one thread.

`target_confirmations/end_confirmations/grace/tail` remain state/runtime/endpoint
parameters owned by the existing Guard state machine and later integration layers.
They are intentionally not duplicated inside this per-window Sherpa provider.

## 4. Real NAS verification

Host: DS920 at the B9-approved NAS address.
Existing container: `compose_sherpa-wyoming_1`.
Runtime: existing sherpa-onnx 2.0.1 CPU environment.

The exact official model was persisted at:

`/volume1/docker/tivoo-sherpa-wyoming/models/speaker/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`

The updated preparation script was run against the real persistent model tree with
the B9 manifest. All existing KWS/STT/TTS assets plus the new speaker asset passed
SHA-256 verification.

B8-equivalent 1000 ms / 250 ms benchmark, 3 warmups + 25 measured iterations:

| Metric | Result |
| --- | ---: |
| model load | 1686.69 ms |
| p50 inference | 106.20 ms |
| p95 inference | **109.04 ms** |
| max inference | 121.64 ms |
| realtime gate | **PASS: 109.04 ms < 250 ms step** |

A B9 provider smoke in the same container runtime produced:

- anchor status: `ready`;
- model dimension: 192;
- same-audio decision: `target`, score `1.0`;
- measured decision inference: about 111.38 ms;
- simulated unavailable model: `degraded` with the original reason, no exception.

Temporary B9 code/model copies inside the running container were removed after the
smoke. The persistent model asset was intentionally retained for deployment.
The existing production container was not restarted or hot-patched; it remained
`healthy` and its normal healthcheck still reported wake/ASR/TTS plus device-ASR
ready.

## 5. Automated regression

The implementation was developed test-first for:

- optional model loading and bad/missing asset fail-open;
- anchor/window protocol and connection-local session ownership;
- duplicate anchor, malformed geometry, close cleanup and follow-up session reset;
- target/non-target/uncertain/insufficient/degraded decisions;
- independent bounded target execution and queue-full degradation;
- device-port-only custom events;
- unchanged Wyoming Describe/device-ASR behavior;
- compose/model-preparation wiring.

Final full Sherpa/Wyoming suite: **169 passed, 1 existing `audioop` deprecation warning**.
B9-touched Python files also pass Ruff; the deployment script passes `bash -n`,
Python service sources pass `compileall`, and `git diff --check` is clean.

## 6. Scope exclusions

B9 does not implement the HA target client/window scheduler (B10), conversation
runtime/follow-up ownership wiring (B11), server target endpoint integration (B12),
or no-target behavior (B13). No ESP32 firmware was flashed and no S3 audio output
was used.
