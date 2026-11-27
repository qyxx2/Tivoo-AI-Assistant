"""Target Speaker Guard V1 Batch 1 pure state-machine contracts."""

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


def _machine(*, enabled=True):
    config = TargetSpeakerStateConfig(
        target_confirmations=2,
        end_confirmations=2,
        target_end_grace_ms=100,
    )
    return TargetSpeakerStateMachine(config, enabled=enabled)


def _confirm_target(machine):
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640), now_ms=0)
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 640, 1280), now_ms=20)
        is GuardTransition.TARGET_CONFIRMED
    )
    assert machine.state is GuardState.TARGET_ACTIVE


def test_requires_consecutive_target_evidence_and_keeps_earliest_stable_offset():
    machine = _machine()

    assert machine.state is GuardState.WAIT_TARGET
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640), now_ms=0)
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 640, 1280), now_ms=20)
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 1280, 1920), now_ms=40)
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 1920, 2560), now_ms=60)
        is GuardTransition.TARGET_CONFIRMED
    )

    assert machine.state is GuardState.TARGET_ACTIVE
    assert machine.first_target_offset == 1280
    assert machine.last_target_offset == 2560


def test_short_natural_pause_enters_grace_then_target_resumes():
    machine = _machine()
    _confirm_target(machine)

    assert (
        machine.push(
            _analysis(GuardDecision.INSUFFICIENT_SPEECH, 1280, 1920),
            now_ms=40,
        )
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.TARGET, 1920, 2560), now_ms=80)
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_ACTIVE
    assert machine.last_target_offset == 2560


def test_sustained_non_target_after_grace_ends_confirmed_target():
    machine = _machine()
    _confirm_target(machine)

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 1280, 1920), now_ms=40)
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 1920, 2560), now_ms=80)
        is GuardTransition.NONE
    )
    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 2560, 3200), now_ms=160)
        is GuardTransition.TARGET_ENDED
    )
    assert machine.state is GuardState.TARGET_ENDED
    assert machine.last_target_offset == 1280


def test_uncertain_never_counts_as_stable_missing_target_evidence():
    machine = _machine()
    _confirm_target(machine)

    assert (
        machine.push(_analysis(GuardDecision.UNCERTAIN, 1280, 1920), now_ms=40)
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.UNCERTAIN, 1920, 2560), now_ms=200)
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE

    assert (
        machine.push(_analysis(GuardDecision.NON_TARGET, 2560, 3200), now_ms=220)
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.TARGET_GRACE


def test_degraded_enters_terminal_fallback():
    machine = _machine()

    assert (
        machine.push(
            _analysis(
                GuardDecision.DEGRADED,
                0,
                0,
                reason="backend unavailable",
            ),
            now_ms=0,
        )
        is GuardTransition.FALLBACK
    )
    assert machine.state is GuardState.FALLBACK

    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640), now_ms=20)
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.FALLBACK


def test_reset_clears_target_history_for_every_session():
    machine = _machine()
    _confirm_target(machine)
    assert machine.first_target_offset == 0
    assert machine.last_target_offset == 1280

    machine.reset(enabled=True)

    assert machine.state is GuardState.WAIT_TARGET
    assert machine.first_target_offset is None
    assert machine.last_target_offset is None
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 5000, 5640), now_ms=1000)
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.WAIT_TARGET


def test_disabled_state_ignores_analysis_until_reset_enabled():
    machine = _machine(enabled=False)

    assert machine.state is GuardState.DISABLED
    assert (
        machine.push(_analysis(GuardDecision.TARGET, 0, 640), now_ms=0)
        is GuardTransition.NONE
    )
    assert machine.state is GuardState.DISABLED

    machine.reset(enabled=True)
    assert machine.state is GuardState.WAIT_TARGET
