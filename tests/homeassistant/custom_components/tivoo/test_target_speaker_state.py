"""Wake-Anchored Target Activity Guard V1 pure state-machine contracts."""

from custom_components.tivoo.target_speaker import (
    GuardDecision,
    GuardState,
    GuardTransition,
    SpeakerAnalysis,
    TargetSpeakerStateConfig,
    TargetSpeakerStateMachine,
)


def _analysis(decision, start_offset, end_offset, *, score=None, reason=None):
    return SpeakerAnalysis(
        decision=decision,
        start_offset=start_offset,
        end_offset=end_offset,
        score=score,
        reason=reason,
    )


def _machine(*, anchor_ready=False):
    config = TargetSpeakerStateConfig(
        target_confirmations=2,
        end_confirmations=2,
        target_end_grace_bytes=1280,
    )
    machine = TargetSpeakerStateMachine(config)
    if anchor_ready:
        machine.begin_session(anchor_ready=True)
    return machine


def _confirm_target(machine):
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 640, 1280))
        is GuardTransition.TARGET_CONFIRMED
    )
    assert machine.state is GuardState.TARGET_ACTIVE


def test_new_session_waits_for_anchor_and_pre_anchor_analysis_is_inert():
    machine = _machine()

    assert machine.state is GuardState.WAIT_ANCHOR
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.WAIT_ANCHOR
    assert machine.first_target_offset is None
    assert machine.last_target_offset is None

    machine.anchor_ready()

    assert machine.state is GuardState.WAIT_TARGET
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640))
        is GuardTransition.NONE
    )


def test_anchor_ready_requires_consecutive_target_evidence():
    machine = _machine(anchor_ready=True)

    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 640, 1280))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 1280, 1920))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 1920, 2560))
        is GuardTransition.TARGET_CONFIRMED
    )

    assert machine.state is GuardState.TARGET_ACTIVE
    assert machine.first_target_offset == 1280
    assert machine.last_target_offset == 2560


def test_non_target_grace_uses_audio_end_offsets_not_wall_time():
    machine = _machine(anchor_ready=True)
    _confirm_target(machine)

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 1280, 1920))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 1920, 2560))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 2560, 3200))
        is GuardTransition.TARGET_ENDED
    )
    assert machine.state is GuardState.TARGET_ENDED
    assert machine.last_target_offset == 1280


def test_uncertain_breaks_grace_and_restarts_continuous_missing_evidence():
    machine = _machine(anchor_ready=True)
    _confirm_target(machine)

    machine.push(_analysis(GuardDecision.NON_TARGET, 1280, 1920))
    machine.push(_analysis(GuardDecision.NON_TARGET, 1920, 2560))
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.UNCERTAIN, 2560, 3200))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 3200, 3840))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 3840, 4480))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 4480, 5120))
        is GuardTransition.TARGET_ENDED
    )


def test_insufficient_speech_breaks_grace_instead_of_counting_as_non_target():
    machine = _machine(anchor_ready=True)
    _confirm_target(machine)

    machine.push(_analysis(GuardDecision.NON_TARGET, 1280, 1920))
    machine.push(_analysis(GuardDecision.NON_TARGET, 1920, 2560))
    assert (
        machine.push(_analysis(GuardDecision.INSUFFICIENT_SPEECH, 2560, 3200))
        is GuardTransition.NONE
    )

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 3200, 3840))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 3840, 4480))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE


def test_target_resume_returns_active_and_updates_last_target_offset():
    machine = _machine(anchor_ready=True)
    _confirm_target(machine)

    machine.push(_analysis(GuardDecision.NON_TARGET, 1280, 1920))
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.TARGET, 1920, 2560))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_ACTIVE
    assert machine.last_target_offset == 2560


def test_session_that_never_confirmed_target_cannot_end():
    machine = _machine(anchor_ready=True)

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 0, 640))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 640, 3200))
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 3200, 6400))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.WAIT_TARGET


def test_degraded_or_explicit_failure_enters_terminal_fallback():
    machine = _machine(anchor_ready=True)

    assert (
        machine.push(
            _analysis(
                GuardDecision.DEGRADED,
                0,
                0,
                reason="backend unavailable",
            )
        )
        is GuardTransition.FALLBACK
    )
    assert machine.state is GuardState.FALLBACK
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.FALLBACK

    other = _machine()
    assert other.fallback("reference unavailable") is GuardTransition.FALLBACK
    assert other.state is GuardState.FALLBACK


def test_begin_session_resets_target_history_and_can_start_with_ready_anchor():
    machine = _machine(anchor_ready=True)
    _confirm_target(machine)

    machine.begin_session(anchor_ready=True)

    assert machine.state is GuardState.WAIT_TARGET
    assert machine.first_target_offset is None
    assert machine.last_target_offset is None
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 5000, 5640))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.WAIT_TARGET


def test_invalid_or_regressing_offsets_fail_open_after_anchor_ready():
    odd = _machine(anchor_ready=True)
    assert (
        odd.push(_analysis(GuardDecision.TARGET, 1, 640))
        is GuardTransition.FALLBACK
    )
    assert odd.state is GuardState.FALLBACK

    stale = _machine(anchor_ready=True)
    assert (
        stale.push(_analysis(GuardDecision.TARGET, 0, 640))
        is GuardTransition.NONE
    )
    assert (
        stale.push(_analysis(GuardDecision.TARGET, 0, 640))
        is GuardTransition.FALLBACK
    )
    assert stale.state is GuardState.FALLBACK


def test_terminal_target_ended_ignores_late_analysis():
    machine = _machine(anchor_ready=True)
    _confirm_target(machine)
    machine.push(_analysis(GuardDecision.NON_TARGET, 1280, 1920))
    machine.push(_analysis(GuardDecision.NON_TARGET, 1920, 2560))
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 2560, 3200))
        is GuardTransition.TARGET_ENDED
    )

    assert (
        machine.push(_analysis(GuardDecision.TARGET, 3200, 3840))
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_ENDED
    assert machine.last_target_offset == 1280


def test_no_target_is_a_distinct_terminal_from_wait_target_only():
    machine = _machine(anchor_ready=True)

    assert machine.no_target() is GuardTransition.NO_TARGET
    assert machine.state is GuardState.NO_TARGET
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640))
        is GuardTransition.NONE
    )
    assert machine.fallback("late") is GuardTransition.NONE

    active = _machine(anchor_ready=True)
    _confirm_target(active)
    assert active.no_target() is GuardTransition.NONE
    assert active.state is GuardState.TARGET_ACTIVE
