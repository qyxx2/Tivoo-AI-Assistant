# Wake-Anchored Target Activity Guard V1 — B8 empirical gate

Date: 2026-11-28
Branch: `feature/target-speaker-guard-v1`
Scope: Batch 8 only
Result: **NO-GO — B9+ HOLD**

## 1. Gate conclusion

B8 does **not** authorize CAMPPlus as the production target-activity backend.

The exact retained CAMPPlus model still satisfies the real-NAS compute budget, but the mandatory wake-anchor generalization evidence is not available: neither the repository workspace nor the NAS artifact store contains a reproducibly labelled corpus with **two different real speakers A/B**, each providing a real S3 WakeNet wake reference plus same-speaker commands at the required near/normal-use distances, together with real-TV and other-person negatives.

This is a hard evidence failure, not a claim that CAMPPlus has been technically disproved. Per the B8 contract, absence of the mandatory empirical evidence cannot be converted into a PASS by reusing generated audio, unlabeled PCM, old enrollment data, or a single-user threshold. Therefore:

- no target/non-target thresholds are frozen;
- no wake-relative anchor slice is frozen for production;
- no target-enter/end confirmation counts or grace/tail values are frozen;
- no readiness/freshness budget is frozen;
- `no_target_enabled=false`;
- B9 and later production batches remain blocked.

## 2. Probe migration completed

`scripts/target_speaker_probe.py` was changed from the old fixed-user enrollment workflow to a wake-anchor case workflow.

The probe now:

- accepts a manifest of per-wake cases rather than building a persistent/multi-utterance enrollment mean;
- computes one anchor embedding from that wake reference only;
- derives a candidate anchor slice from `wake_event_offset_samples`, `wake_word_length_samples`, and explicit pre/post margins, while treating wake length only as an empirical hint rather than an exact word-start coordinate;
- compares sliding command/negative windows against that per-wake anchor;
- records model and sample SHA-256 values;
- reports score summaries and optional `target / uncertain / non_target` decision counts;
- never emits or persists embeddings;
- keeps `--benchmark-only` for compute-budget measurements.

Focused RED→GREEN tests cover manifest provenance fields, wake-relative slicing, and the uncertain band between non-target and target thresholds.

## 3. Exact model fingerprint

Candidate:

`3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`

SHA-256:

`e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25`

The downloaded probe copy matched the fingerprint already required by the implementation plan before any benchmark was run.

## 4. Real NAS compute benchmark

Environment observed during this B8 run:

- NAS CPU: Intel Celeron 1005M @ 1.90 GHz
- Sherpa container: `compose_sherpa-wyoming_1`
- Python: 3.11.18
- `sherpa_onnx`: 2.0.1
- provider: CPU
- threads: 1
- analysis step used for budget comparison: 250 ms
- warmup: 3
- measured iterations: 25

| Window | p50 | p95 | max | p95 < 250 ms step |
| --- | ---: | ---: | ---: | --- |
| 800 ms | 84.05 ms | 92.97 ms | 98.01 ms | PASS |
| 1000 ms | 106.53 ms | 109.33 ms | 109.53 ms | PASS |
| 1200 ms | 115.23 ms | 129.04 ms | 137.91 ms | PASS |

The compute side remains qualified. These timings do **not** establish speaker separation and therefore do not freeze `analysis_window_ms` or `analysis_step_ms`.

## 5. Mandatory corpus provenance audit

### Repository / ignored workspace

No `.superpowers/target-activity-gate/` wake-anchor corpus existed before B8.

Existing audio was rejected for the gate when provenance did not prove the required identity/acoustic condition:

- `.superpowers/self-wake-20261127/case-*.pcm` and `identity-*.pcm`: Qwen response/playback artifacts; their metadata explicitly says they do not connect to HA/ESP32 and they are not microphone speaker samples.
- local prompt PCM files: fixed assistant prompt audio, not real target speech.
- old Qwen/STT WAV fixtures: synthetic or test-path fixtures, not a two-person S3 wake-anchor corpus.
- historical AEC/live fragments: no reproducible target identity, distance, TV condition, or B6 wake-reference ownership.

### NAS persistent artifacts

The NAS artifact audit found audio such as:

- `p65b10/ab.pcm`
- `ready-prompt-stale-tts-owner/http/tivoo-continuous-voiced.wav`
- `p68-b88-task6-.../evidence/wake*.wav`
- `self-wake-*.pcm`

None has the B8-required combination of:

1. real S3 enhanced wake-reference provenance from the B5/B6 path;
2. a labelled real-person identity A or B;
3. same-person command linkage;
4. near/normal-use distance and position labels;
5. real-TV negative condition;
6. a second real speaker for cross-person negative and independent wake→command acceptance.

They are therefore not reclassified as B8 samples.

## 6. B6 reference / trace alignment status

B6 was previously accepted only in host/build tests and had not been deployed to the real S3/HA runtime. The current production HA copy also did not expose `wake_reference_v1`.

B8 did **not** flash/deploy B5/B6 merely to produce an unlabeled single-speaker reference, because that would still fail the mandatory two-person empirical gate and would not justify changing the live runtime.

Consequently, the required one-round comparison between:

- B6 HA-assembled `WakeReference`; and
- the one-shot `CONFIG_TIVOO_P68_CALIBRATION_TRACE` timeline

remains unperformed. This missing evidence is part of the NO-GO result and must be completed on a future B8 re-entry before any PASS can be declared.

## 7. Parameter freeze

| Parameter | B8 result |
| --- | --- |
| backend/model | CAMPPlus exact model is compute-qualified only; production **not authorized** |
| `wake_reference_history_ms` | not frozen |
| anchor pre/post margin | not frozen |
| anchor slice rule | probe candidate implemented; production rule not frozen |
| `analysis_window_ms` | not frozen; 800/1000/1200 all meet compute budget |
| `analysis_step_ms` | not frozen; 250 ms used only for benchmark |
| target threshold/rule | not frozen |
| non-target threshold/rule | not frozen |
| uncertain band | concept supported by probe; numeric bounds not frozen |
| target enter confirmations | not frozen |
| target-end confirmations/grace | not frozen |
| `tail_ms` | not frozen |
| anchor readiness/freshness | not frozen |
| worker freshness/queue policy | not frozen |
| no-target | **disabled** |
| target-end p95 budget | not measurable without valid labelled command endings |

No single-user or example threshold is substituted for the missing empirical data.

## 8. Re-entry condition

A future B8 rerun may replace this NO-GO only after explicit short-lived capture of:

- speaker A: real wake reference + multiple commands, near and normal-use medium distance;
- speaker B: same, without changing per-user configuration;
- real TV dialogue at usual position/volume;
- A↔B cross-person negatives;
- at least one wake where the B6 HA assembler output is byte/boundary aligned against the one-shot P68 trace;
- app/model hashes and acoustic labels for every retained sample.

The same threshold/rule must then work across both speakers. If short wake embeddings remain unstable, same-speaker wake→command scores overlap TV/other-person scores, or a shared rule cannot be found, CAMPPlus becomes a technical NO-GO and the next backend remains wake-reference-conditioned PVAD/target-activity.

## 9. Scope and cleanup

This B8 run:

- did not connect the Guard to a production endpoint;
- did not add a target provider to Sherpa/Wyoming;
- did not change HA conversation/local-intent/Qwen/TTS/display behavior;
- did not flash either ESP32;
- did not restart HA, Sherpa, or Qwen;
- did not collect or persist raw human microphone audio;
- used the NAS Sherpa container only for offline model benchmark execution;
- removed the temporary model/probe copy from the running Sherpa container after benchmarking.

B9+ remains prohibited until a later B8 run produces a genuine PASS.
