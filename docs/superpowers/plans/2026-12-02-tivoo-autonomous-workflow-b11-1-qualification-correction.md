# B11.1 Builder Qualification Correction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make BuilderCapabilityManifestV1 and skill qualification truthfully reflect the full design contracts before B12/B13 consume them.

**Architecture:** Keep B11's Builder container and workspace implementation intact. Enumerate every canonical Builder Tool in the Manifest, mark not-yet-implemented discovery/validation tools unavailable, and require the create/revise discovery/validation minimum before `ready=true`. Downgrade skill records whose existing B11 evidence did not actually exercise their workflow.

**Tech Stack:** Python, pytest, Home Assistant custom component, Builder HTTP service.

**Spec:** `docs/superpowers/specs/2026-11-30-tivoo-autonomous-workflow-design.md`; contract §§24–26 in `docs/superpowers/specs/2026-11-30-tivoo-autonomous-workflow-contract-matrix.md`.

## Global Constraints

- Do not implement the B12 Reasoning Tool Broker or Deep Reasoner.
- Do not expose unqualified tools/skills as usable.
- Preserve B11 workspace/security/resource behavior.
- Real NAS evidence must match the final deployed image digest.

## Review Focus

- Missing canonical discovery tools must keep full Builder ready=false.
- An unavailable canonical tool must still have a traceable Manifest record.
- Client-side ready check must not disagree with Builder-side ready calculation.
- Old verified skill records without per-skill simulation evidence must not remain usable.
- Existing stale-fingerprint invalidation must continue to work.

### Task 1: Correct Manifest and ready gate

**Files:** `services/workflow_builder/server.py`, `homeassistant/custom_components/tivoo/workflows/builder.py`, related tests.

- [x] Add RED tests for canonical tool enumeration and ready=false while required discovery/validation tools are unavailable.
- [x] Implement the minimum manifest/ready changes without B12 handlers.
- [x] Run focused tests GREEN.

### Task 2: Correct qualification evidence and production snapshot

**Files:** B11/B11.1 evidence/report, plan/ledger.

- [x] Downgrade skills lacking actual B11 simulation evidence.
- [x] Rebuild/redeploy final Builder image on NAS and capture live Manifest.
- [x] Verify security/resource facts remain unchanged in meaning and full ready=false for the correct reason.
- [x] Run focused + workflow regression, lint/compile, diff/secret checks, commit.
