# Target Speaker Guard V1 — B4 backend empirical gate

Date: 2026-11-28
Branch: `feature/target-speaker-guard-v1`
Scope: Batch 4 only
Result: **NO-GO**

## 1. Gate conclusion

B4 does not authorize production speaker-verification integration unless the same backend can both:

1. keep up with the selected realtime analysis step on the real NAS; and
2. show an acceptable target-user vs real-TV separation interval using the actual S3 SR-AFE 16 kHz mono S16LE ingress chain.

The first condition passes for the retained CAMPPlus candidate. The second condition cannot be demonstrated from the available evidence: there is no reproducibly labelled corpus containing multiple target-user utterances at near/medium distance plus real TV dialogue at the normal TV position/volume. Per TSG-C20/C101/C102/C103, thresholds and hysteresis therefore remain **unfrozen** and server-target speaker decisions stay disabled.

This is a completed empirical gate with a NO-GO outcome, not a partial production implementation. B5 and later batches must not proceed from this result as if B4 had passed.

## 2. Real NAS environment

Test host: `192.168.3.94`

- CPU: Intel Celeron 1005M @ 1.90 GHz, 2 logical CPUs.
- Memory observed during preflight: about 3.8 GiB total.
- Existing speech container: `compose_sherpa-wyoming_1`.
- Existing runtime: Python 3.11.18, `sherpa_onnx 2.0.1`.
- Existing sherpa runtime exposes `SpeakerEmbeddingExtractor`, `SpeakerEmbeddingExtractorConfig`, and `SpeakerEmbeddingManager`.
- Home Assistant container itself does not have `sherpa_onnx`; heavy inference therefore must not be moved into the HA event loop.
- All inference in this batch used local CPU provider only. No speaker PCM/profile was sent to a cloud service.

Candidate deployment shape for a future PASS is a bounded local NAS worker/provider using the existing sherpa-onnx runtime, with HA consuming only bounded results. B4 did not add a service, socket, HA integration, or production worker.

## 3. Candidate models and fingerprints

Models were fetched only for the empirical probe and copied to temporary NAS/container paths. They are not committed.

| Candidate | Embedding dim | SHA-256 |
| --- | ---: | --- |
| `3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx` | 192 | `e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25` |
| `wespeaker_zh_cnceleb_resnet34.onnx` | 256 | `f86cd6c509f331f0e20b07bd48d1b2eb7de54202643401c4e84695ac861a0e5a` |

Both hashes were checked against the current `k2-fsa/sherpa-onnx` speaker-recognition release checksum file before benchmarking.

## 4. NAS inference benchmark

Probe geometry used a deterministic 16 kHz mono 1 s waveform in the same normalized sample domain used after S16LE decoding. Timing measures `SpeakerEmbeddingExtractor.compute()`; 3 warmups are excluded. This isolates model inference budget. It is **not** a speaker-separation acceptance sample.

All rows below are real executions on the NAS CPU.

| Backend | Threads | Window | Step used for budget check | n | p50 | p95 | max |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| CAMPPlus | 1 | 800 ms | 250 ms | 20 | 83.34 ms | 85.63 ms | 86.20 ms |
| CAMPPlus | 1 | 1000 ms | 250 ms | 25 | 108.41 ms | 126.98 ms | 132.61 ms |
| CAMPPlus | 1 | 1200 ms | 250 ms | 20 | 114.40 ms | 117.28 ms | 118.07 ms |
| WeSpeaker CN-Celeb ResNet34 | 1 | 1000 ms | 250 ms | 25 | 312.32 ms | 314.13 ms | 316.36 ms |

The CAMPPlus candidate satisfies the realtime compute-budget side of TSG-C92 across the contract's 800–1200 ms analysis-window range with a 250 ms probe step. WeSpeaker does not leave acceptable margin for a 200–300 ms step on this 2-core NAS and is dropped from the B4 shortlist.

**Retained candidate only:** CAMPPlus, CPU provider, one inference thread. It is not production-enabled because the separation gate below did not pass.

## 5. Actual-S3 PCM evidence audit

B4 requires scores from the actual S3 SR-AFE ingress chain, not from generated audio.

Evidence checked:

- `.superpowers/self-wake-20261127/case-*.pcm` and `identity-*.pcm` are generated Qwen response/playback fixtures. Their metadata explicitly says they do not connect to HA/ESP32 and the generator captures Qwen `audio.delta`; they are invalid as speaker-verification enrollment/negative samples.
- Historical B8.8 WAV fixtures were created for synthetic command-path tests and are not a labelled target-speaker corpus.
- `docs/superpowers/reports/evidence/2026-11-23-p68-live-pcm/aec-on-original.wav` is 16 kHz mono S16LE but is an unlabeled low-level AEC diagnostic fragment (about 1.94 s, RMS about 10.8 before normalization). Its provenance does not establish target identity, distance, or TV normal-volume condition; it is therefore not used to calibrate a threshold.
- Control Center / turn history has real transcripts and timing but intentionally does not retain raw microphone PCM, so it cannot reconstruct the required speaker corpus.

No generated, unlabeled, or differently sourced file was reclassified as a target-user or TV sample.

## 6. Explicit capture path

The repository already has the bounded one-shot `p68_trace` calibration path. When explicitly enabled it can export enhanced AFE PCM for a short calibration interval; the current production `esp32/firmware/sdkconfig` has:

`# CONFIG_TIVOO_P68_CALIBRATION_TRACE is not set`

That is the correct default. B4 did not turn trace into an always-on recorder and did not add another capture path.

An arbitrary capture during this session would still lack the required labels ("target near", "target medium", "TV at normal position/volume"), so it would not satisfy TSG-C101/C102. The gate therefore stops instead of collecting an unlabeled clip and pretending it is calibration evidence.

## 7. Parameter freeze status

Because the identity-separation gate failed, the following values are intentionally **not frozen**:

| Parameter | B4 status |
| --- | --- |
| backend/model | CAMPPlus retained as the only performance-qualified candidate; not enabled |
| `analysis_window_ms` | not frozen; 800/1000/1200 all meet compute budget |
| `analysis_step_ms` | not frozen; 250 ms used only as benchmark geometry |
| `accept_threshold` | not set |
| `retain_threshold` | not set |
| target-enter hysteresis / confirmation count | not set |
| `target_end_grace_ms` | not set |
| endpoint tail | not set |

This deliberately follows TSG-C20/C21/C43/C90/C101/C102/C103: CPU timing alone is insufficient to invent speaker thresholds or state timing.

## 8. Probe tooling

`scripts/target_speaker_probe.py` is an offline-only B4 tool. It:

- accepts only 16 kHz mono S16LE WAV/raw PCM;
- computes speaker embeddings in a local sherpa-onnx process;
- can build an in-memory enrollment mean from explicitly supplied files;
- reports only similarity summaries and model/timing metadata, not raw embeddings;
- measures p50/p95/max inference latency;
- does not connect to HA, the S3, Qwen, or any network service itself.

The tool is suitable for rerunning the same B4 gate once a labelled real S3 corpus exists. It is not imported by production HA code.

## 9. Safety / scope record

During B4:

- no production HA behavior was changed;
- no S3 firmware was flashed;
- no S3 audio-output command or physical playback test was issued;
- no threshold was copied from examples or other devices;
- no model binary or raw user audio is committed;
- B5 or later implementation was not started.

Temporary model copies were used only for the NAS benchmark and are removed during B4 cleanup.

## 10. Re-entry condition

A future B4 rerun may change NO-GO to PASS only after collecting, through the explicit actual-S3 SR-AFE path:

- multiple target-user utterances at near distance;
- multiple target-user utterances at medium distance;
- real TV dialogue at the normal TV position and usual volume;
- optionally additional human negative samples.

The same CAMPPlus fingerprint must then be used to produce positive/negative score distributions, choose false-accept-first thresholds, verify multi-window confirmation/hysteresis, and freeze window/step/grace/tail. If no usable separation interval exists, the correct result remains NO-GO.
