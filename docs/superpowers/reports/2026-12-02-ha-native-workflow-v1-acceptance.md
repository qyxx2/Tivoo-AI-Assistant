# Tivoo HA-Native Workflow V1 — B6 Final Acceptance

Date: 2026-12-02
Branch: `feature/tivoo-autonomous-workflows`
B6 base: `e30a6bb`

## Result

**Overall: PASS**

B6 retires the custom Tivoo WorkflowRuntime/Registry/Scheduler/Runner/Run Journal and Workflow Builder production path after the HA-native path passed pre-cutover and post-cutover gates. Home Assistant Automation is now the durable definition and execution authority; workflow-agent remains a management/planning sidecar, not an execution dependency.

Two optional/forbidden checks are reported separately rather than fabricated:

- **Second-provider portability smoke: UNAVAILABLE.** Production has one configured OpenAI-compatible provider/model (`qwen3.8-flash`, `responses`) and no alternate provider configuration. No extra model call was made merely to manufacture portability evidence.
- **Real Tivoo acoustic playback during B6: UNAVAILABLE by safety constraint.** B6 explicitly prohibited Tivoo sound. Voice/control logic was covered by automated B4/B6 regressions without causing real audio output.

No amplifier control, MPD playback, Tivoo audio output, or household-device action was used for acceptance.

## Frozen stack

- Home Assistant: `2026.11.0`
- HA-MCP: upstream `9.3.0`
- OpenAI Agents SDK: `0.26.2`
- OpenAI Python: `3.62.2`
- MCP Python: `2.3.0`
- Qualified provider/model: `qwen3.8-flash`
- Qualified API mode: `responses`
- Optional local classifier: **not required**; deterministic capability routing remained the V1 route authority.

## Legacy inventory and migration

Production legacy Registry path `/config/tivoo/control-center/workflows/registry.json` did not exist at B6 start.

- Legacy user-workflow count: **0**
- Migration: **no-op**
- No existing user workflow was changed or guessed into a new representation.
- The cutover therefore did not create a period where the same user rule could be active in both runtimes.

## Pre-cutover real functional acceptance

**PASS**

Using only disposable `input_boolean` Helpers and Tivoo-owned test Automations through the production HA-MCP/workflow-agent path:

- time trigger + condition + two actions: PASS
- state trigger + choose/wait: PASS
- list/detail/trace: PASS
- enable/disable read-back: PASS
- manual run with false condition and zero actions: PASS
- update/read-back: PASS
- stale `config_hash` conflict: PASS
- delete/read-back: PASS

Elapsed time for the isolated pre-cutover real acceptance sequence: **45.21 s**.

All six Helpers and both Automations were removed. Final active B6 test configuration objects: **0**. Home Assistant may retain normal orphaned entity-registry tombstones for deleted entities; these are not active entities.

No Planner/provider call was required for this acceptance sequence.

## Cutover

**PASS**

Production startup no longer creates `tivoo_workflow_runtime`. The retained Draft/interaction/router path is HA-native and Qwen workflow reads now use workflow-agent list/detail/traces rather than the removed Registry/Run Journal/Interaction Link authority.

The retained Qwen read-only workflow tool surface is:

- `tivoo__workflow_search`
- `tivoo__workflow_get`
- `tivoo__workflow_list`
- `tivoo__workflow_recent_runs`
- `tivoo__workflow_run_get`

`workflow_recent_voice_links`, legacy `handoff_workflow_request`, and `delegate_reasoning` are retired and are not restored merely to preserve an obsolete tool count.

Production HA was restarted only for the required cutover/persistence checks. No amplifier or Tivoo audio action was performed.

## Post-cutover failure isolation

### Provider-only failure

**PASS**

With the Planner deliberately absent, deterministic workflow reads remained available and planning returned explicit `planner_unavailable`; no provider call was attempted for the deterministic path.

### workflow-agent outage

**PASS**

A disposable HA Automation was scheduled and enabled, then `tivoo-workflow-agent` was stopped across its trigger time. Home Assistant remained running and executed the Automation independently. After the sidecar was restored:

- target Helper state proved the action occurred;
- HA Trace contained one run (`e872e0f940353e0893d7287d4b355268`);
- the disposable Automation and Helper were deleted.

This proves an existing HA Automation does not depend on workflow-agent or the retired Tivoo scheduler to execute.

### Management failure latency

**PASS after one B6 fix**

Final self-review reproduced a real production failure mode: after stopping `tivoo-workflow-agent`, a Control Center workflow list request could remain pending because the HA-side native client reused the Planner-oriented 100 s total timeout without a bounded sidecar connection timeout.

A TDD regression first failed with `ClientTimeout.connect=None`. The client now retains the 100 s total budget for long Planner responses while bounding sidecar connection establishment to 3 s.

After deploying only `workflows/native_client.py` and restarting HA once, a production HA-container probe using the same private workflow-agent configuration measured:

- sidecar healthy: **578.3 ms**, `status=ok`, owned count 0;
- sidecar stopped: **1.0 ms**, `status=unavailable`;
- sidecar restored healthy: **631.9 ms**, `status=ok`, owned count 0.

The Control Center error-mapping regression `test_workflow_agent_unavailable_is_error_not_empty_list` remains green, so management UI receives an explicit unavailable error instead of an empty success result. The administrator token was not needed for this verification.

### Disabled-state persistence

**PASS**

A disposable Tivoo-owned Automation was disabled, Home Assistant restarted, and workflow-agent read-back still reported `enabled=false` with a valid `config_hash`.

## Runtime retirement and Builder cleanup

**PASS**

Production consumer search and final filesystem checks show:

- no legacy workflow runtime module remains active in the production Tivoo workflow directory;
- no Workflow Builder container exists;
- repository Builder deployment and service are removed;
- no production import consumes Registry/Compiler/Runner/Scheduler/Run Journal;
- HA setup regression asserts `"tivoo_workflow_runtime" not in hass.data`.

The production hashes for the eight retained B6 runtime files match the development tree exactly:

- `__init__.py`
- `const.py`
- `llm.py`
- `control_center/workflow_websocket.py`
- `workflows/__init__.py`
- `workflows/errors.py`
- `workflows/interaction.py`
- `workflows/orchestrator.py`

## Timing facts

The architecture keeps stage timings separate rather than treating Planner latency as voice first-response latency.

From the previously frozen B3 production Control Center history, successful `speech_end -> playing` segments (`n=24`) were:

- average: **1051.9 ms**
- p50: **571 ms**
- p90: **1976 ms**
- p95: **4112 ms**
- maximum: **4239 ms**
- contract hard ceiling: **5000 ms**

From the B5 production HA-native CRUD smoke:

- create Planner: **31.94 s**
- create commit: **1.75 s**
- revise commit: **1.72 s**

The long Planner stage remains outside the first-ACK critical path; B3/B4 tests cover artificial Planner delay, concurrent LOCAL/FAST turns, stale-result fencing, cancel/discard, supersede, and barge-in semantics.

## Regression evidence

Final post-cleanup development verification:

- full Tivoo HA suite before the final connection-timeout finding, run 1: **1074 passed, 0 failed**
- full Tivoo HA suite before the final connection-timeout finding, run 2: **1074 passed, 0 failed**
- final full Tivoo HA suite after the connection-timeout fix: **1075 passed, 0 failed**
- native/B4/Control Center focused regression after that fix: **38 passed**
- workflow-agent gateway/service/server focused suite: **26 passed**
- `git diff --check`: PASS
- Ruff on all changed Python files: PASS
- `compileall` for retained Tivoo workflow/LLM/Control Center Python: PASS

The first post-cleanup full run exposed six stale historical exact-tool-set/count assertions that still expected the retired `workflow_recent_voice_links` tool. Root cause was the obsolete test expectation, not a missing production capability. Those assertions were updated to the intentional 33-tool surface; the six failures then passed 6/6 before the green full-suite reruns.

Full `tests/services/workflow_agent` collection is not a valid developer-host gate in this repository environment because the repo venv intentionally lacks `openai-agents` and pytest auto-loading has a pre-existing `httpx/httpx2` plugin-order conflict. B6 does not change workflow-agent Planner code; the affected gateway/service/server subset passed 26/26 and the production workflow-agent/HA-MCP stack remained healthy.

## Safety / cleanup

- No production HA administrator credential was printed or passed to a model.
- No B6 Planner/provider token spend was incurred.
- No amplifier control or Tivoo audio output was performed.
- No NAS stress/load test was performed.
- `homeassistant`, `tivoo-ha-mcp`, and `tivoo-workflow-agent` were healthy at final production inspection.
- The final HA restart was required only to load the bounded sidecar-connect timeout fix; no device/audio action was triggered.
- Active disposable B6 Automation/Helper configuration objects: **0**.

## Acceptance conclusion

The HA-native workflow V1 satisfies the B6 retirement gate: Home Assistant is the sole formal workflow execution authority, Tivoo no longer starts the custom workflow runtime, Qwen reads HA-native facts, the Builder/runtime deployment is retired, failure of the Planner/sidecar does not stop existing HA Automations, and the final relevant regression is green.
