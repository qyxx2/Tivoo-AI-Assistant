# HA-native workflow B3 — capability router and background planner lifecycle

- Branch: `feature/tivoo-autonomous-workflows`; implementation base: `bd4a1bd`.
- Scope: B3 only from `2026-12-02-tivoo-ha-native-workflow-implementation-plan.md`.
- B4 realtime Planner/TTS wiring, B5 Control Center management UI, and B6 migration are not implemented in this batch.

## S3 first-play baseline without new playback

The B3 latency baseline was derived read-only from the production Home Assistant Control Center JSONL history rather than producing a new Tivoo utterance, because this batch explicitly forbids Tivoo sound.

Source environment:
- production Home Assistant 2026.11.0 on the NAS;
- files `/config/tivoo/control-center/turns-2026-11-29.jsonl` through `turns-2026-12-02.jsonl`;
- successful `local` turns with all required timing segments present;
- speech-end -> S3 playing is reconstructed from `stt_finalize_ms + local_route_ms + response_prepare_ms` (or the equivalent existing prepare segment), matching the Control Center observer boundaries.

Observed sample: **n=24**, average **1051.9 ms**, p50 **571 ms**, p90 **1976 ms**, p95 **4112 ms**, minimum **383 ms**, maximum **4239 ms**.

B3 therefore records a reproducible workflow ACK budget of **4500 ms**, while retaining the contract hard ceiling of **5000 ms**. B4 must verify actual workflow ACK playback against this budget under injected Planner delay. No new Tivoo playback was triggered for this measurement.

## Implemented boundary

The router is now a deterministic local capability router instead of a generic complexity scorer. Its production lanes are `LOCAL`, `WORKFLOW_READ`, `WORKFLOW_MANAGE`, `WORKFLOW_PLAN`, `CLARIFY`, and `FAST`. Generic code-generation or “deep analysis” wording no longer escalates into the workflow Planner; ordinary questions remain on the existing FAST/Qwen path.

Routing features are explicit capability facts: persistent/future intent, workflow reference/mutation/read/manage, condition, wait/multi-step, Draft reference/interaction, ambiguity and active Draft state. A low-confidence vague future action such as “晚上把灯关了” yields an explicit clarification result. The deterministic corpus passed, so no local classifier or new model dependency was added.

The production satellite text entry now performs this pure capability check before any side-effecting local matcher. Future/repeating workflow utterances therefore cannot first execute an immediate HA action. Only a preliminary `FAST` result is allowed into the existing local matcher, after which a successful immediate match becomes `LOCAL`. An active Draft no longer blocks an unrelated immediate local command.

Qwen's production workflow tool surface is now read-only. The legacy `handoff_workflow_request` and `delegate_reasoning` tools were removed, so an ordinary FAST/Qwen turn cannot make Qwen the authority that upgrades itself into workflow/deep routing. Existing workflow read tools remain available.

Existing `DraftStore` / `ForegroundTaskState` remain the only interaction state. `validating` is reused for planning in flight. The Draft adds only `planning_request_id` and `planner_ms`; proposal staging checks both the interaction revision and planning request identity.

`WorkflowOrchestrator.start_workflow_plan()` persists the validating Draft, starts the Deep Planner in a Home Assistant background task, and returns `planning_started` without awaiting the provider. `revise_workflow_plan()` supersedes the same Draft with a newer request. Explicit discard/cancel, revision changes, or request replacement make late Planner completion a no-op. There is no second Job database and no global conversation lock.

`route_ms` is emitted through the existing route diagnostic record and `planner_ms` is retained on the Draft. Planner text/tool traces are not copied into normal voice context.

## TDD and validation

Initial B3 RED suite: **33 failed / 5 passed**, demonstrating the old `WORKFLOW_REASONING` / `COMPLEX_REASONING` semantics and missing background lifecycle.

After the minimal implementation and root-cause fixes:
- B3 router + lifecycle: **38 passed**.
- Router/Draft/Interaction/Orchestrator/native focused suite: **84 passed**.
- Qwen/satellite + workflow tool regressions: **70 passed** before the final tool-surface cleanup.
- Qwen read-only tool-surface / historical MCP compatibility checks after removing routing authority: **52 passed**.
- B3 production-entry targeted tests: **7 passed**.
- Full Tivoo integration suite before the final Qwen tool-surface cleanup: **1348 passed / 2 failed**.
- Final frozen-code focused B3/voice/MCP suite: **176 passed**.
- Final repository Home Assistant suite at B3 completion: **1583 passed / 2 failed**.
- Post-B3 baseline repair: **1585 passed / 0 failed**.

The two former scheduler failures were traced to a test-only clock mismatch: `WorkflowScheduler._now` was fixed at 2026-12-01 while Home Assistant timer helpers still used the real wall clock. Once the existing `freezer` fixture was applied to that recovery test, both parameter cases passed without any production scheduler change.

Static verification:
- Ruff passes for all B3-changed workflow/test files.
- `assist_satellite.py` passes with the repository's pre-existing broad-exception lint exemptions; the unrelated existing BLE001 sites were not changed.
- Python `compileall` passed.
- `git diff --check` passed.

## Safety and deployment

The NAS was used only for read-only production Control Center latency history. The production HA administrator token was not read or used. No AVR command, Tivoo playback, household device action, package installation, HA restart, or NAS stress test was performed.

No NAS deployment is required for B3's isolated capability-router/background-lifecycle proof. Real workflow Planner-to-voice wiring and actual delayed-Planner ACK playback belong to B4.

## Execution rulings

1. Use existing production Control Center timing history for the required S3 first-play baseline because new Tivoo sound is prohibited in this batch. If historical segment semantics later prove incomparable, B4 must re-measure before acceptance.
2. Include the minimal `assist_satellite._async_route_transcript` pre-gate although the plan's indicative B3 file list omitted it, because HNW-C041/HNW-C065 require the production text entry to prevent future rules from executing as immediate local actions and to keep unrelated LOCAL turns usable while a Draft exists.
3. Do not install a local classifier because the deterministic corpus satisfies the B3 ambiguity gate.
