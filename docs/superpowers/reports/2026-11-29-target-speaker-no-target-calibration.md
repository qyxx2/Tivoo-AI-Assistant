# Target Speaker Guard no-target calibration and implementation

Date: 2026-11-29
Branch: `fix/target-speaker-no-target`
Base: local `main` at `f78fd12`

## Scope

This follow-up enables the previously gated B13 `no-target` clean cancel. It does not change CAMPPlus, target-end thresholds, S3 AFE, STT, local intent, Qwen routing, or the server-target normal EOF path.

## Empirical gate

The calibration corpus contains 25 operator rounds: 5 quiet commands, 5 commands under TV dialogue, 4 valid command-plus-TV-tail rounds, and 10 wake-plus-TV/no-command rounds. The first five originally recorded under the third test were reclassified as no-command TV rounds per the operator's correction; one later third-test round had no usable audio.

Production CAMPPlus with the already-calibrated `target=0.40` / `non_target=0.25`, 1000 ms windows and 250 ms steps was replayed against the captured first-session PCM/decisions.

The chosen rule is deliberately asymmetric:

- no-target eligibility starts only for an anchor-ready session;
- every analyzed window must be confident `non_target`;
- any `target`, `uncertain`, or `insufficient_speech` permanently disqualifies only the optional no-target path for that MIC session;
- backend degradation still fail-opens the whole Guard as before;
- at least 2000 ms of confident non-target analysis span is required;
- the last result must be within the existing 500 ms freshness budget at the deadline;
- deadline starts at `COMMAND_GATE`: 4750 ms first turn, 5750 ms follow-up.

The deadlines preserve the full legal S3 speech-start budget (3/4 s), then allow 1.25 s for two overlapping 1 s identity windows at 250 ms step, plus the existing 500 ms freshness budget.

Offline gate result with the recorded corpus:

- target-bearing command rounds cancelled: **0/14**;
- no-command TV rounds satisfying the strict all-non-target rule: **4/10**;
- all other no-command rounds fail open because they contain uncertainty or insufficient analysis.

This is a conservative first production gate. It prioritizes avoiding false cancellation over intercepting every TV-only round and does not claim multi-user/general-TV coverage.

## Lifecycle

No-target is a controlled cancel, not a normal EOF:

`WAIT_TARGET -> NO_TARGET -> AudioSessionManager.async_stop_session(session_id, "no_target_speaker") -> MIC_CAPTURE_STOP`

It never sets `endpoint_source=server_target`. The normal local owner is retired before STT can produce a valid transcript, so local intent/Qwen/TTS are not entered. Control Center records endpoint source `cancel` plus bounded no-target deadline/evidence telemetry.

A callback self-cancellation race was also covered: `async_stop_session()` synchronously reports `on_session_end()`, so Guard cleanup must not cancel the callback task that is currently performing the stop notification. Cleanup now preserves only `asyncio.current_task()` while still cancelling stale callback tasks.

## Validation

Focused Guard/state/integration/Control Center tests cover:

- independent first/follow-up deadlines;
- minimum evidence and freshness;
- target/uncertain/insufficient permanent no-target disqualification;
- stale/session fencing;
- callback self-cancellation;
- existing target-end callback cancellation on supersede;
- current-turn-only no-target stop;
- bounded Control Center telemetry.

Final validation on the isolated worktree:

- full Tivoo HA suite: **902 passed**;
- `git diff --check`: PASS;
- Ruff on all changed files: PASS after excluding two pre-existing `BLE001` findings and the associated historical `RUF100` suppression in `assist_satellite.py`; no new lint finding remains;
- focused `compileall`: PASS.

No raw PCM or speaker embeddings are committed to the repository.
