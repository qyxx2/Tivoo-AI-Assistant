# Autonomous Workflow External Prerequisite Qualification Supplement

- Date: 2026-11-30
- Branch: `feature/tivoo-autonomous-workflows`
- Base qualification: `d8ce06c` / B0
- Scope: only external/environment capabilities that could invalidate the architecture if discovered too late.
- This supplement does not implement B1+ workflow behavior and does not mutate real HA entities or play new audio.
- Detailed machine-readable probe evidence: `docs/superpowers/reports/evidence/autonomous-workflow-external-prerequisite-qualification.json`.
- **Qualification loader authority:** `docs/superpowers/reports/evidence/autonomous-workflow-qualification.json`; the exact same payload is deployed to HA default path `/config/tivoo_autonomous_workflow_qualification.json`. B0/Post-B0 detail files are evidence sources, not parallel manifests.

## Ruling

There is **no external feasibility blocker before B1**. The interfaces on which the core design depends are either verified on the real NAS/HA deployment or have a concrete fallback that does not require redesigning Registry/Runner/Control Center.

The remaining gates are implementation/acceptance gates at their owning batches, not unknown external interfaces:
- B11 must build the Builder container and wire a Reasoning Gateway credential; the provider API itself is already verified.
- B19 must do one explicit deterministic-TTS end-to-end playback qualification before precise proactive speech is marked ready.
- A specific “Qwen account balance” API is **not** qualified. B17 has a verified authenticated read-only DashScope endpoint for the connector/credential architecture gate, but balance remains a separate capability.

## Verified / frozen capabilities

| Capability | Status | Real interface / observation | Ruling / fallback |
|---|---|---|---|
| Registry atomic replace primitive | **verified** | Python `os.replace(src, dst)` in the real HA `/config/tivoo` mount; replaced file read back the expected revision and probe files were removed | B1 may use same-directory temp → close → `os.replace`; no HA Store dependency |
| HA Script control-flow kernel | **verified** | B0 HA-SCRIPT-01..10: `cv.SCRIPT_SCHEMA -> async_validate_actions_config -> homeassistant.helpers.script.Script.async_run()`; `Script.async_stop()`; service `response_variable` works | Unsupported future Script semantics shrink Capability Catalog; no second Python control-flow interpreter |
| HA admin WebSocket guard | **verified** | `homeassistant.components.websocket_api.require_admin(handler)`; built-in execute-script path uses this gate | Workflow mutation WebSocket uses the same admin gate |
| HA local-time scheduler API | **verified** | `homeassistant.helpers.event.async_track_time_change(hass, action, hour=None, minute=None, second=None)`; calculation delegates to `homeassistant.util.dt.find_next_time_expression_time(now, seconds, minutes, hours)` | B8 uses HA local-time semantics, not a custom cron/DST algorithm |
| HA DST spring behavior | **verified** | Europe/Berlin 2026-03-29 nonexistent 02:30 resolves to 2026-03-30 02:30+02:00 | missing wall-clock time is skipped to next valid matching day |
| HA DST fall behavior | **verified** | From 2026-10-25 02:45 fold=0, next 02:30 is 2026-10-25 02:30+01:00 fold=1 | repeated wall-clock time can fire in second fold; use HA helper unchanged |
| Deployed HA timezone | **verified** | `Asia/Shanghai` from real HA storage | Scheduler records this environment fact; timezone changes invalidate time registrations |
| Deep Reasoner provider transport | **verified** | DashScope OpenAI-compatible `POST https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions`, current known-good model `qwen3.8-flash` | This is the guaranteed fallback model/endpoint; a stronger model may replace it only after the same qualification |
| Provider function tool calling | **verified** | harmless function `echo_probe(value:int)` returned `finish_reason=tool_calls`, name `echo_probe`, arguments `{"value":7}` | B13 Tool Broker can use ordinary OpenAI-compatible function tools |
| Provider strict structured output | **verified** | `response_format.type=json_schema`, `strict=true` returned schema-valid `{"status":"ok","value":7}` with HTTP 200 | B13 does not need markdown-fence parsing or a guessed JSON recovery protocol |
| Provider credential exists | **verified-present** | qwen-audio-agent compose uses `/volume1/docker/qwen-audio-agent/config/config.env` (mode `0600`); `QWEN_AUDIO_MEMORY_API_KEY`, `QWEN_AUDIO_MEMORY_BASE_URL`, and `QWEN_AUDIO_MEMORY_MODEL` are present. Values were never printed or copied into evidence | No new credential is required. B11/B13 deployment may source only these named values into the trusted Reasoning Gateway; never mount the whole qwen env into Builder |
| Authenticated read-only external connector candidate | **verified** | `GET https://dashscope.aliyuncs.com/compatible-mode/v1/models` with the existing provider credential returned HTTP 200, 191 model records and included the configured model | If no more domain-relevant read-only connector is configured at B17, use this operation as the minimum real Connector/Credential gate; this does **not** imply account-balance support |
| Superpowers skill source | **verified-source** | ccc has pinned Superpowers `7.0.1` at `~/.codex/plugins/cache/openai-curated-remote/superpowers/7.0.1/skills/`; `using-superpowers/SKILL.md` and the planned skill set are readable; plugin metadata declares MIT and upstream `https://github.com/obra/superpowers` | B11 packages/pins this skill tree into Builder `/skills` read-only; runtime must not depend on ccc remaining online |
| Qwen text input API | **verified** | `QwenRealtimeBridge.async_run_text(owner, text, on_event, *, on_result=None) -> QwenResult` | usable for natural announcement speech after owner arbitration |
| Qwen text → physical playback path | **verified underlying path** | Existing real Qwen turns have matching `qwen_playback_playing_ms` and `qwen_playback_completed_ms` facts; examples on 2026-11-30 completed at 18.431 s and 6.244 s from turn start | B19 still creates an AnnouncementService owner/queue; it does not need a new audio transport |
| Qwen concurrent owner | **unavailable by current bridge contract** | `async_run_text` raises `RuntimeError("Previous Qwen owner has not been retired")` when another owner exists | AnnouncementService queues and starts only after the conversational owner retires; no concurrent-owner design |
| Qwen per-announcement tool-disable | **unavailable by current HA bridge interface** | `create_turn` and `async_run_text` expose no per-call tool policy; text input event carries only text | exact/action-free announcements use deterministic TTS; natural non-critical completion speech may use Qwen |
| Qwen strict verbatim guarantee | **unavailable as a guaranteed contract** | current path is generative; no bridge-level verbatim mode exists | names, amounts, times and other exact facts use deterministic TTS |
| Qwen structured user context read | **verified** | From the HA container: authenticated `GET http://127.0.0.1:3101/api/memory` with existing `TIVOO_QWEN_GATEWAY_TOKEN` returned HTTP 200, two documents `user` and `memory`, with revisions | User Context Bridge may read this API directly; it remains read-only and never asks Qwen to “remember” by generation |
| Deterministic TTS provider/path | **degraded / concrete** | Real Assist pipelines `Astrbot` and `Tivoo Device STT` use `tts.sherpa_onnx_matcha_baker`, language `zh-CN`, voice `0`. HA 2026.11 exposes `tts.generate_media_source_id(...)` → `media_source.async_resolve_media(...) -> PlayMedia`; its `ResultStream.url` is `/api/tts_proxy/<token>`. Tivoo already exposes `adapter.async_send_tts_play(playback_id, url, mime_type, *, session_id=...)` | B19 only has to prove one arbitrary-text resolved TTS resource reaches matching Tivoo playback completion. Until then precise proactive speech is not ready, but the fallback transport/API is fully identified |
| Builder container | **unavailable now, in-scope to create** | NAS Docker inventory has no workflow Builder container | Not an external blocker: B11 owns the container/service. It must package the pinned skills, workspace tools and provider manifest before Builder status can become ready |

## Exact external contracts to freeze

### Deep Reasoner

Trusted Reasoning Gateway calls:

```text
POST https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions
Authorization: Bearer <reasoning-provider credential ref>
model: qwen3.8-flash   # known-good fallback
tools: OpenAI-compatible function tools
tool_choice: auto/explicit as needed
response_format:
  type: json_schema
  json_schema:
    strict: true
    schema: <ReasoningResultV1 schema>
```

The model key is a model-provider secret, not a workflow/business credential. It belongs at the trusted Reasoning Gateway boundary and is never exposed to Builder tools, generated code assets, Registry, Run Journal or Reasoning Trace. The real NAS Compose 1.28.5 supports `--env-file`; the existing `/volume1/docker/qwen-audio-agent/config/config.env` is already a working Docker env file but is **not shell-source-safe** because values may contain spaces. The frozen deployment path is therefore: use Compose `--env-file` for interpolation and map only `QWEN_AUDIO_MEMORY_API_KEY/BASE_URL/MODEL` into dedicated `TIVOO_REASONING_PROVIDER_*` variables on the trusted Gateway/HA service. Do not `source` the file and do not expose all qwen variables. A transient HA-container probe using only those selected variables completed the same provider request with HTTP 200 and exact `HA_PROVIDER_OK`.

### User Context

```text
GET http://127.0.0.1:3101/api/memory
Authorization: Bearer <existing TIVOO_QWEN_GATEWAY_TOKEN>
response.documents[] -> user / memory documents with revision
```

Only bounded fact extraction from these structured documents may enter a ReasoningRequest. No PATCH is needed by autonomous workflows V1.

### Time scheduling

```python
homeassistant.helpers.event.async_track_time_change(
    hass, action, hour=..., minute=..., second=...
)
homeassistant.util.dt.find_next_time_expression_time(
    now, seconds, minutes, hours
)
```

Do not implement an independent DST/cron engine.

### Deterministic TTS fallback

```python
media_id = homeassistant.components.tts.generate_media_source_id(
    hass,
    message=<exact text>,
    engine="tts.sherpa_onnx_matcha_baker",
    language="zh-CN",
    options={"voice": "0"},
)
play_media = await homeassistant.components.media_source.async_resolve_media(
    hass, media_id, target_media_player=None
)
# play_media.url is backed by /api/tts_proxy/<token>
await adapter.async_send_tts_play(
    playback_id, <HA-internal absolute URL>, play_media.mime_type,
    session_id=<endpoint session>
)
```

The first two calls are the real HA 2026.11 media-source/TTS contract and the last call is the existing Tivoo transport contract. B19 still validates the configured engine/options and the physical playback receipt end-to-end before marking exact proactive speech ready.

### Read-only connector minimum gate

```text
GET https://dashscope.aliyuncs.com/compatible-mode/v1/models
Authorization: Bearer <registered credential_ref>
```

B17 may use it only as the minimum real credential-injection/read-only connector qualification if no more useful existing connector is ready. It is not evidence for billing/balance APIs.

## Blocking gates by batch

1. **B1–B10:** no newly discovered external blocker. B1's real filesystem primitive and B8's HA timezone/DST API are now verified.
2. **B11/B13:** cannot mark Builder/Reasoner ready until the new Builder exists and the HA/trusted Reasoning Gateway service declares the selective `TIVOO_REASONING_PROVIDER_*` mapping. This is an implementation gate, not a missing external dependency: the source env, Compose `--env-file` mechanism, HA outbound route, credential, endpoint, model, tool calling and strict structured output have all been proven.
3. **B13:** if the selected production model differs from `qwen3.8-flash`, rerun tool-call + strict-json-schema probes for that exact model. Failure does not redesign the system; fall back to the verified model.
4. **B17:** no generic connector-architecture blocker because an authenticated read-only DashScope operation is already known. Any specific account API such as “Qwen balance” remains unqualified until its real endpoint/schema is found.
5. **B19:** precise proactive speech is the only remaining external behavior that can still block that feature's full ready status. The deterministic TTS provider is configured, but one real arbitrary-text playback-completion probe is still required. If that probe fails, workflow execution remains valid and voice events become degraded/undeliverable; exact facts must not fall back to generative Qwen.
6. **B21:** production acceptance must re-run dependency-scoped qualification after any HA/Qwen/provider/skill fingerprint change.

## Evidence notes

No secret value was printed or persisted in this report. Probes were read-only except for a temporary file created/replaced/deleted under `/config/tivoo`. No real HA entity/service action was invoked and no new audio was played.
