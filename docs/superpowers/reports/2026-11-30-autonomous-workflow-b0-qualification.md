# Autonomous Workflow B0 Qualification Baseline

- Generated at: `2026-11-30T11:23:00.808610Z`
- Scope: B0 only — qualification models, side-effect-free probe harness, and factual environment evidence.
- No Registry, Runner, Scheduler, workflow mutation path, UI, real entity action, or audio playback was created or exercised.

## Environment

| Fact | Observed | Evidence |
|---|---|---|
| NAS / HA | Synology DS920 / Linux 4.4.180+; `ghcr.io/home-assistant/home-assistant:2026.11.0`; container `running` | `probe://environment/nas` |
| HA Core | `2026.11.0` | `probe://environment/nas` |
| Tivoo deployed manifest | `0.1.0` | `probe://environment/nas` |
| Tivoo deployed tree fingerprint | `0e8c56f64123f1a183d2aecf6d7f64c4447bac68d9a6d91b6a2ecdc21f58eb8b` | `probe://environment/nas` |
| Qwen bridge deployed fingerprint | `b4e1343262730b0d26bf86c9dcf02a5f8ae5199136e161c7b44bd69cb1773040` | `probe://environment/nas` |
| Development base HEAD | `75ae0bbf16af169bc992dfc34c274e92a12f9cd4` | `probe://environment/development` |
| Development Tivoo tree fingerprint | `fd22178fcece7939d63a14f49e1a3cff1e945df142d832461adc466caf019617` | `probe://environment/development` |

The deployed Tivoo tree is **not byte-identical** to the development tree used for this B0 implementation. Therefore this baseline does not claim the local Git HEAD is the deployed integration revision; the deployed content fingerprint above is the authority for the NAS probe.

## HA Script qualification

The probe ran inside the real NAS Home Assistant image, but created a separate in-process Home Assistant instance with temporary `probe.*` services. No service from the user’s running HA instance and no real entity/device was touched.

| Gate | Status | Observation | Evidence |
|---|---|---|---|
| HA-SCRIPT-01 | **verified** | minimal sequence -> ScriptRunResult | `probe://HA-SCRIPT-01` |
| HA-SCRIPT-02 | **verified** | running_before_stop=True; running_after=False; follow_on=False | `probe://HA-SCRIPT-02` |
| HA-SCRIPT-03 | **verified** | choose/template observed=[{'service': 'capture', 'value': 5}] | `probe://HA-SCRIPT-03` |
| HA-SCRIPT-04 | **verified** | wait timeout=ScriptRunResult; cancel running_after=False | `probe://HA-SCRIPT-04` |
| HA-SCRIPT-05 | **verified** | repeat observed=['count', 'count', 'a', 'b', 1, 2, 1, 2] | `probe://HA-SCRIPT-05` |
| HA-SCRIPT-06 | **verified** | parallel failure propagated=HomeAssistantError | `probe://HA-SCRIPT-06` |
| HA-SCRIPT-07 | **verified** | target_observed=True; bad_schema=MultipleInvalid; observed=[{'service': 'strict', 'value': 7, 'device_id': ['00000000000000000000000000000001']}] | `probe://HA-SCRIPT-07` |
| HA-SCRIPT-08 | **verified** | response_variable observed=[{'service': 'capture', 'value': 42}, {'service': 'strict', 'value': 42}] | `probe://HA-SCRIPT-08` |
| HA-SCRIPT-09 | **verified** | instrumentation observed=['step-1:start', 'step-1:end']; uses explicit instrumentation service; HA trace is not authoritative | `probe://HA-SCRIPT-09` |
| HA-SCRIPT-10 | **verified** | success=ScriptRunResult; failure=HomeAssistantError; cancel running_after=False; Script cancel has no independent terminal enum; Runner must retain its stop intent | `probe://HA-SCRIPT-10` |

## HA admin WebSocket qualification

- Status: **verified** — evidence `probe://ha/admin-websocket`.
- Installed API: `websocket_api.require_admin(func: WebSocketCommandHandler) -> WebSocketCommandHandler`.
- `execute_script` uses the admin gate: `True`.
- Real validation/execution path: `cv.SCRIPT_SCHEMA -> async_validate_actions_config -> Script.async_run`.

## Qwen / voice qualification

| Capability | Status | Observation | Evidence |
|---|---|---|---|
| `async_run_text` | **verified** | (self, owner: 'QwenTurnOwner', text: 'str', on_event: 'Callable[[dict], None]', *, on_result: 'Callable[[QwenResult], None] / None' = None) -> 'QwenResult' | `probe://qwen/async_run_text` |
| `single_owner_guard` | **verified** | RuntimeError:Previous Qwen owner has not been retired | `probe://qwen/single_owner_guard` |
| `text_to_pcm_playback` | **unverified** | No safe runtime evidence collected in B0 | `probe://qwen/text_to_pcm_playback` |
| `tool_disable` | **unverified** | No safe runtime evidence collected in B0 | `probe://qwen/tool_disable` |
| `verbatim` | **unverified** | No safe runtime evidence collected in B0 | `probe://qwen/verbatim` |
| `owner_arbitration` | **unverified** | No safe runtime evidence collected in B0 | `probe://qwen/owner_arbitration` |
| `user_context` | **unverified** | No safe runtime evidence collected in B0 | `probe://qwen/user_context` |

`async_run_text=verified` means the deployed bridge exposes the inspected text-input interface. It does **not** mean text→PCM→playback completion is qualified; that remains `unverified` because B0 deliberately did not force audio output.

## Builder qualification

- `builder.container`: **unavailable** — evidence `probe://builder/observation`.
- Real NAS Docker inventory contained no autonomous-workflow Builder candidate. No image digest, tool version, provider capability, skill version, workspace path, or resource limit was fabricated.

## Limitations / rulings frozen by B0

1. HA-SCRIPT-09 is qualified through explicit compiler-inserted instrumentation service events; HA trace is observational input only and is not a future Run Journal authority.
2. HA-SCRIPT-10 cancellation is distinguishable only when the future Runner retains its own stop/cancel intent; `Script.async_stop()` itself does not provide a distinct cancellation terminal enum.
3. Qwen `text_to_pcm_playback`, `tool_disable`, `verbatim`, complete `owner_arbitration`, and `user_context` remain `unverified`; later batches must not infer them from method existence.
4. Builder is `unavailable` in the observed NAS Docker environment. If a Builder is introduced later, it requires a fresh qualification and must not inherit guessed tool/skill/provider facts.
5. Environment invalidation is dependency-scoped: HA Script records depend on HA Core; Qwen records depend on the Qwen bridge fingerprint; unrelated fingerprint changes do not promote or invalidate unrelated records.

## B0 result

B0 establishes a factual qualification baseline and manifest skeleton. It does not make any later workflow subsystem ready by itself. Later batches may consume only records whose status and environment fingerprint remain valid.
