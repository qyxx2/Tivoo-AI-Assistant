# Question-tail Listening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Reuse only the final three question-mark frames of the existing `question()` animation for wake confirmation and real command listening.

**Architecture:** Add one derived preset that slices the existing `question()` output instead of duplicating pixels. Point `WAKE_CONFIRMED` and real `ACTIVE_LISTENING` lifecycle transitions at that preset; keep thinking, idle, follow-up waiting, and pre-wake candidate behavior unchanged.

**Tech Stack:** Python, Home Assistant custom integration, pytest.

**Spec:** User-approved behavior in current conversation; no separate design document.

## Global Constraints
- Reuse `question()` frames 5–7 exactly; do not redraw them.
- Do not modify Guard behavior or thinking animation.
- Do not introduce new transport/protocol behavior.

## Review Focus
- Wake-confirmed state must render the derived question-tail preset.
- Real command listening must render the same preset.
- Derived frames/delays must equal `question()[-3:]` exactly.
- Pre-wake candidate and follow-up-wait semantics must remain unchanged.
- Existing display/lifecycle tests must stay green.

### Task 1: Derived preset and lifecycle mapping

**Files:**
- Modify: `homeassistant/custom_components/tivoo/presets/emotion_presets.py`
- Modify: `homeassistant/custom_components/tivoo/display_state.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_display_state.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_assist_satellite.py`

**Interfaces:**
- Produces preset `question_listening`, returning the final three frames and delays from `question()`.
- Wake and real active-listening transitions consume `question_listening`.

- [ ] Add failing tests for exact tail reuse and wake/listening mappings.
- [ ] Run focused tests and confirm failure because `question_listening` does not yet exist / mappings still use old presets.
- [ ] Implement `question_listening()` and register it.
- [ ] Replace wake-confirmed and real active-listening mappings with `question_listening`.
- [ ] Run focused display/assist tests, then the Tivoo HA suite.
