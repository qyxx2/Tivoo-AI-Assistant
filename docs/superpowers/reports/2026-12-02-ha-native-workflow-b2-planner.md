# HA-native workflow B2 — planner and Draft reuse

- Branch: `feature/tivoo-autonomous-workflows`; implementation base: `5635c25`.
- Scope: B2 only from `2026-12-02-tivoo-ha-native-workflow-implementation-plan.md`.
- No B3 router/background lifecycle, B4 voice, B5 UI or B6 runtime migration is enabled.

## Implemented boundary

`POST /v1/plan` uses the upstream OpenAI Agents SDK and configured OpenAI-compatible model. It reads the bundled HA skill guide, discovers entities and, for an update, reads an owned automation and its actual `config_hash`. Ownership lookup during planning never initializes a Label. The model receives an explicit read-only MCP allowlist; commit remains deterministic and independent of provider availability.

The service generates proposal/request identity and forces confirmation. It checks native configuration container shapes and static entity, Script, area and device references before returning a confirmable candidate. HA remains the final native configuration validator during commit; this service does not implement another workflow IR or HA interpreter. Duplicate named candidates require selection, and a selected entity must remain in the generated configuration.

The HA integration has a JSON-only HTTP client, with no OpenAI/Agents SDK dependency or provider credential. Existing DraftStore persistence, TTL, endpoint foreground, selection consumption and confirmation gates are reused. A selection replans the same Draft from saved request text/context. Replanning failure marks the Draft failed and releases foreground; revision checks reject an intervening edit. Confirmation binds a digest of the exact saved Proposal; it never calls the model again. Update confirmation and commit retain the source hash.

## Validation

- Service suite: 47 passed.
- Draft/Interaction/native focused suites: 46 passed.
- Both initial feature tests and independent review fixes were observed RED before GREEN.
- Python compilation and `git diff --check`: passed.
- Ruff: new planner/client and changed HA workflow/test files pass. Existing server/service/gateway lint findings were reproduced from the base revision; no unrelated lint cleanup was performed.
- Final full repository result: **1572 passed, 2 pre-existing scheduler failures**, 7 warnings (273.25 seconds). The identical two failures reproduce on the clean base; B2 focused gates and NAS smoke pass.

The original full run passed 1570 tests and failed these two legacy scheduler cases:

- `test_interval_recovery_only_latest_once_across_restart[0-missed]`
- `test_interval_recovery_only_latest_once_across_restart[120-verified_success]`

Both failures were reproduced using a clean archive of `5635c25`. Their journal contained extra interval runs before the assertion. They are not changed in B2. HA tests are invoked with `PYTHONPATH=homeassistant` and Home Assistant imported before pytest, to satisfy the pre-existing `httpx2.alias_httpx()` startup order. Service tests use a separate environment containing the pinned Agents/OpenAI/MCP stack.

## Independent review

A read-only independent reviewer found and reproduced missing selection-to-replan wiring, entity substitution/default ambiguity, ownership initialization during planning, malformed/unresolved native references, and a stranded Draft after replan failure. Each received a failing regression test and a fix. No minor findings were deferred. Review of B3–B6 behavior was excluded because those batches are not authorized; their existing code is preserved.

## Real NAS qualification

**PASS:** real NAS `Home Assistant 2026.11.0` + upstream `HA-MCP 9.3.0` + `openai-agents 0.26.2` / `openai 3.62.2` / `mcp 2.3.0` + `qwen3.8-flash` in qualified Responses mode.

The actual HA-side HTTP client and existing DraftStore/Orchestrator performed natural-language plan → saved summary/config inspection → explicit confirmation of that saved Proposal → commit → HA config/hash read-back → delete → empty ownership-list verification. The automation targeted only disposable `input_boolean.tivoo_b2_probe`, at daily 09:00 with a permanently false condition. No automation run, amplifier operation or Tivoo playback was requested. Plan through cleanup took **47.34 seconds**; no automation remained.

HA and the workflow service ran in disposable containers limited to 640 MiB and 384 MiB respectively, with low CPU shares (the NAS kernel lacks CFS quotas). Observed HA memory was at most about 302 MiB; service memory was about 147 MiB during dependency installation and about 99 MiB during planning. Neither container was OOM-killed. No production HA restart or household device/audio action occurred.

The NAS used an SSH reverse tunnel to this workstation's `127.0.0.1:7897` proxy. Dependency installation succeeded without changing production proxy configuration. Because NAS `/tmp` is `noexec`, native Python dependencies were temporarily placed on its data volume. Both disposable containers, configuration, credentials and dependency directory were removed after smoke; both SSH tunnels and the local MCP process were stopped, and the local temporary credential file was removed. A final NAS check found no B2 containers or directories; production HA remained running with start time `2026-12-01T14:34:18Z`.

Evidence: `evidence/ha-native-workflow-b2-planner.json`.

Two additional upstream **read-only** APIs were checked against the isolated NAS HA before use in deterministic reference validation: `ha_list_floors_areas({})` returned successful topology fields; `ha_get_device(device_id="tivoo_b2_missing_device")` returned `RESOURCE_NOT_FOUND`. They were added explicitly to the read allowlist. An absent/unknown area or device cannot produce a confirmable guessed target.

The tested provider is `qwen3.8-flash` at DashScope's OpenAI-compatible endpoint. Its Chat Completions mode returned Markdown instead of the required structured Proposal and was correctly rejected before any write. The exact B0-qualified Responses mode returned a structured Proposal. This deployment therefore uses `api_mode=responses` with explicit qualification; the Chat Completions adapter remains the configurable compatibility baseline for providers that honor structured output. There is no silent parser/model fallback.

## Execution decisions

1. Continue the clean user-specified feature branch in place. Cost: no additional filesystem isolation.
2. Track B2 manually because the plan uses `B2` headings, which the execution helper cannot parse as `Task N`. Cost: manual ledger bookkeeping.
3. Include the necessary `/v1/plan` server wiring, optional model environment in Compose, gateway read-only lookup and this evidence report although the B2 file list omits them. Cost: a slightly wider B2 diff; no later-batch functionality is enabled.
4. Preserve B3–B6 code and the baseline scheduler defects under the user’s B2-only scope. Cost: those two pre-existing full-suite failures remain for later work.
