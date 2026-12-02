# HA-Native Workflow B0 Qualification

- Date: 2026-12-02
- Branch: `feature/tivoo-autonomous-workflows`
- Baseline HEAD: `d8e08c7a040dd8abeb08b7ce12846b78030c320a`
- Scope: B0 only — HA-MCP + OpenAI Agents SDK + OpenAI-compatible provider qualification.
- Result: **VERIFIED — B0 completion gate is green.**
- Machine-readable evidence: `docs/superpowers/reports/evidence/ha-native-workflow-b0-qualification.json`.

## Safety boundary

No AVR operation, Tivoo audio playback, household entity action, production Home Assistant restart, or NAS stress test was performed.

Production HA was used only for read-only compatibility checks. Administrative mutation was qualified against a disposable Home Assistant `2026.11.0` container on the real NAS, limited to 768 MiB. The highest observed memory was about 435 MiB. The disposable container, its one-day administrator token, Helper, Label, Automation, and configuration directory were removed at the end and independently verified absent.

## Exact versions qualified

| Item | Qualified value |
|---|---|
| Production Home Assistant | `ghcr.io/home-assistant/home-assistant:2026.11.0` |
| HA-MCP | `homeassistant-ai/ha-mcp 9.3.0` |
| HA-MCP source commit | `3f34d3f4c72e85a9ec7fd596efe66bcfe32d08d9` |
| OpenAI Agents SDK | `0.26.2` |
| OpenAI Python | `3.62.2` |
| MCP Python | `2.3.0` |
| Provider model | `qwen3.8-flash` |
| Provider host fingerprint | `dashscope.aliyuncs.com / 5891aed827c4` |

## Production read-only HA-MCP qualification

A temporary HA-MCP 9.3.0 standalone server was bound only to ccc loopback and reached production HA through an SSH loopback tunnel. The production credential authenticated successfully but `auth/current_user` reported `is_admin=false`, so it was deliberately not used for administrative qualification.

The live catalog contained 77 tools. `ha_get_skill_guide` and `ha_search(query="tivoo")` both succeeded against production HA. The required Automation, Trace, Label, and entity-registry tool names were present in the live catalog.

## Isolated administrative qualification

A same-version disposable HA instance was created on the real NAS. A one-day administrator LLAT was created only inside that isolated instance and was never written to repository evidence.

The following real operations passed through HA-MCP:

- created disposable Helper `input_boolean.tivoo_b0_probe`;
- created ownership Label `tivoo_workflow_b0_probe`;
- created Automation `automation.tivoo_b0_probe` with a false top-level condition;
- assigned and read back the ownership Label;
- triggered the Automation with conditions enforced and proved the Helper remained `off`; the trace ended at `condition/0` with `script_execution=failed_conditions`, proving zero Helper actions;
- updated the Automation with the current `config_hash`, changed the condition to true, and received a new hash;
- retried with the stale hash and received `SERVICE_CALL_FAILED` with an explicit modified-since-read conflict;
- triggered again with conditions enforced, observed the disposable Helper become `on`, and read back a finished trace reaching `action/0`;
- removed the Automation and proved a subsequent get returned `RESOURCE_NOT_FOUND`.

### Frozen run semantic

`ha_config_set_automation(run_actions=True)` is not the condition-respecting execution primitive: upstream documents that path as skipping conditions. B0 therefore freezes ordinary execution as `ha_call_service(domain="automation", service="trigger", data={"skip_condition": false})` or an equivalent condition-respecting HA call.

### Frozen write gate

With HA-MCP strict best-practice enforcement enabled, write calls require reading the relevant skill guide and supplying its current `BestPracticeKey`. The key is a published read-receipt value, not a credential, and its literal value is not committed.

## In-process HA-MCP integration

The upstream HA-MCP custom integration was installed into the disposable same-version HA and configured as an in-process server. Its direct listener used port `9584`, loopback scope, Streamable HTTP, and a generated secret path. The exact path and administrator token are not recorded.

An MCP client connected to the generated loopback URL and completed initialization. The in-process server exposed 77 tools; all B0-required tool names were present, and `ha_get_skill_guide` returned 23,749 characters. This qualifies the real in-process integration path rather than only the standalone CLI/server path.

Dependency installation initially failed because the NAS proxy `192.168.3.94:7892` was refusing connections. A temporary IPv6 SSH reverse tunnel exported ccc's working local proxy to the NAS Docker bridge only for the disposable container. No permanent NAS or production HA proxy configuration was changed.

### Compatibility note

Installing `ha-mcp==9.3.0` in the disposable HA image pulled `authlib 1.9.10`; the image also contains `pysenz 1.1.2`, whose metadata declares `authlib<1.8.0`. This did not stop the isolated in-process HA-MCP server from starting or passing the MCP probe, so it is not a B0 blocker. It is a production deployment caution: do not manually inject packages into production, and verify this dependency interaction first if production actually uses an integration depending on `pysenz`.

## Planner read-only boundary

The Agents SDK `MCPServerStreamableHttp` client was configured with a static tool filter. Only `ha_get_skill_guide`, `ha_get_state`, and `ha_search` were visible to the planner. Automation/Label/entity write tools and service-call tools were excluded from the live planner catalog.

Both provider modes completed a real filtered MCP tool loop through `ha_search`:

1. Agents SDK + Chat Completions;
2. Agents SDK + Responses.

The exact provider/model therefore freezes `api_mode = responses`.

## Development baseline

A bare full-repository `.venv/bin/python -m pytest -q` currently fails during test setup with:

```text
RuntimeError: httpx was already imported; call alias_httpx() before any import httpx
```

This is the pre-existing Home Assistant `httpx2.alias_httpx()` import-order environment issue. B0 does not modify unrelated test infrastructure to mask it.

## Completion decision

B0 is complete. The committed probe is intentionally an offline evidence validator: it performs no network calls and no HA writes, so the completion gate can be run repeatedly without credentials or household side effects. B1 is not part of this batch.
