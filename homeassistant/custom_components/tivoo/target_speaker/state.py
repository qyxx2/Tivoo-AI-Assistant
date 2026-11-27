"""Pure Target Speaker Guard state machine."""

from .models import (
    GuardDecision,
    GuardState,
    GuardTransition,
    SpeakerAnalysis,
    TargetSpeakerStateConfig,
)


class TargetSpeakerStateMachine:
    """Consume speaker decisions without performing external side effects."""

    def __init__(
        self,
        config: TargetSpeakerStateConfig,
        *,
        enabled: bool = True,
    ) -> None:
        self._config = config
        self.reset(enabled=enabled)

    @property
    def state(self) -> GuardState:
        return self._state

    @property
    def first_target_offset(self) -> int | None:
        return self._first_target_offset

    @property
    def last_target_offset(self) -> int | None:
        return self._last_target_offset

    def reset(self, *, enabled: bool = True) -> None:
        """Start a fresh MIC-session state."""

        self._state = GuardState.WAIT_TARGET if enabled else GuardState.DISABLED
        self._target_run = 0
        self._target_run_start_offset: int | None = None
        self._missing_run = 0
        self._grace_started_ms: int | None = None
        self._first_target_offset: int | None = None
        self._last_target_offset: int | None = None

    def push(
        self,
        analysis: SpeakerAnalysis,
        *,
        now_ms: int,
    ) -> GuardTransition:
        """Apply one speaker analysis result."""

        if self._state in (
            GuardState.DISABLED,
            GuardState.TARGET_ENDED,
            GuardState.FALLBACK,
        ):
            return GuardTransition.NONE

        if analysis.decision is GuardDecision.DEGRADED:
            self._state = GuardState.FALLBACK
            return GuardTransition.FALLBACK

        if self._state is GuardState.WAIT_TARGET:
            return self._push_wait_target(analysis)

        if self._state is GuardState.TARGET_ACTIVE:
            return self._push_target_active(analysis, now_ms=now_ms)

        return self._push_target_grace(analysis, now_ms=now_ms)

    def _push_wait_target(self, analysis: SpeakerAnalysis) -> GuardTransition:
        if analysis.decision is not GuardDecision.TARGET:
            self._target_run = 0
            self._target_run_start_offset = None
            return GuardTransition.NONE

        if self._target_run == 0:
            self._target_run_start_offset = analysis.start_offset
        self._target_run += 1

        if self._target_run < self._config.target_confirmations:
            return GuardTransition.NONE

        self._state = GuardState.TARGET_ACTIVE
        self._first_target_offset = self._target_run_start_offset
        self._last_target_offset = analysis.end_offset
        self._target_run = 0
        self._target_run_start_offset = None
        return GuardTransition.TARGET_CONFIRMED

    def _push_target_active(
        self,
        analysis: SpeakerAnalysis,
        *,
        now_ms: int,
    ) -> GuardTransition:
        if analysis.decision is GuardDecision.TARGET:
            self._last_target_offset = analysis.end_offset
            return GuardTransition.NONE

        self._state = GuardState.TARGET_GRACE
        self._grace_started_ms = now_ms
        self._missing_run = (
            0 if analysis.decision is GuardDecision.UNCERTAIN else 1
        )
        return GuardTransition.NONE

    def _push_target_grace(
        self,
        analysis: SpeakerAnalysis,
        *,
        now_ms: int,
    ) -> GuardTransition:
        if analysis.decision is GuardDecision.TARGET:
            self._state = GuardState.TARGET_ACTIVE
            self._last_target_offset = analysis.end_offset
            self._missing_run = 0
            self._grace_started_ms = None
            return GuardTransition.NONE

        if analysis.decision is GuardDecision.UNCERTAIN:
            self._missing_run = 0
            return GuardTransition.NONE

        self._missing_run += 1
        grace_started_ms = self._grace_started_ms
        if (
            grace_started_ms is not None
            and now_ms - grace_started_ms >= self._config.target_end_grace_ms
            and self._missing_run >= self._config.end_confirmations
        ):
            self._state = GuardState.TARGET_ENDED
            return GuardTransition.TARGET_ENDED

        return GuardTransition.NONE
