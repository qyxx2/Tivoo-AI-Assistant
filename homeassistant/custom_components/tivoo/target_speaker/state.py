"""Pure Wake-Anchored Target Activity Guard state machine."""

from .models import (
    GuardDecision,
    GuardState,
    GuardTransition,
    SpeakerAnalysis,
    TargetSpeakerStateConfig,
)


class TargetSpeakerStateMachine:
    """Consume speaker decisions without performing external side effects."""

    def __init__(self, config: TargetSpeakerStateConfig) -> None:
        self._config = config
        self.begin_session()

    @property
    def state(self) -> GuardState:
        return self._state

    @property
    def first_target_offset(self) -> int | None:
        return self._first_target_offset

    @property
    def last_target_offset(self) -> int | None:
        return self._last_target_offset

    def begin_session(self, anchor_ready: bool = False) -> None:
        """Start a fresh MIC-session state."""

        self._state = (
            GuardState.WAIT_TARGET if anchor_ready else GuardState.WAIT_ANCHOR
        )
        self._target_run = 0
        self._target_run_start_offset: int | None = None
        self._missing_run = 0
        self._grace_start_offset: int | None = None
        self._first_target_offset: int | None = None
        self._last_target_offset: int | None = None
        self._last_analysis_start: int | None = None
        self._last_analysis_end: int | None = None

    def anchor_ready(self) -> None:
        """Enable target analysis for a session whose wake anchor is ready."""

        if self._state is GuardState.WAIT_ANCHOR:
            self._state = GuardState.WAIT_TARGET

    def fallback(self, reason: str) -> GuardTransition:
        """Fail open for the current session without producing target EOF."""

        del reason
        if self._state in (GuardState.TARGET_ENDED, GuardState.NO_TARGET):
            return GuardTransition.NONE
        self._state = GuardState.FALLBACK
        return GuardTransition.FALLBACK

    def no_target(self) -> GuardTransition:
        """Enter the calibrated no-target terminal only before target activation."""

        if self._state is not GuardState.WAIT_TARGET:
            return GuardTransition.NONE
        self._state = GuardState.NO_TARGET
        return GuardTransition.NO_TARGET

    def push(self, analysis: SpeakerAnalysis) -> GuardTransition:
        """Apply one speaker analysis result."""

        if self._state in (
            GuardState.TARGET_ENDED,
            GuardState.NO_TARGET,
            GuardState.FALLBACK,
        ):
            return GuardTransition.NONE

        if self._state is GuardState.WAIT_ANCHOR:
            return GuardTransition.NONE

        if analysis.decision is GuardDecision.DEGRADED:
            return self.fallback(analysis.reason or "backend degraded")

        if not self._accept_offsets(analysis):
            return self.fallback("invalid or regressing analysis offsets")

        if self._state is GuardState.WAIT_TARGET:
            return self._push_wait_target(analysis)

        if self._state is GuardState.TARGET_ACTIVE:
            return self._push_target_active(analysis)

        return self._push_target_grace(analysis)

    def _accept_offsets(self, analysis: SpeakerAnalysis) -> bool:
        start = analysis.start_offset
        end = analysis.end_offset
        if start < 0 or end < start or start % 2 or end % 2:
            return False
        if self._last_analysis_start is not None and start < self._last_analysis_start:
            return False
        if self._last_analysis_end is not None and end <= self._last_analysis_end:
            return False

        self._last_analysis_start = start
        self._last_analysis_end = end
        return True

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

    def _push_target_active(self, analysis: SpeakerAnalysis) -> GuardTransition:
        if analysis.decision is GuardDecision.TARGET:
            self._last_target_offset = analysis.end_offset
            return GuardTransition.NONE

        if analysis.decision is GuardDecision.NON_TARGET:
            self._state = GuardState.TARGET_GRACE
            self._missing_run = 1
            self._grace_start_offset = analysis.end_offset

        return GuardTransition.NONE

    def _push_target_grace(self, analysis: SpeakerAnalysis) -> GuardTransition:
        if analysis.decision is GuardDecision.TARGET:
            self._state = GuardState.TARGET_ACTIVE
            self._last_target_offset = analysis.end_offset
            self._missing_run = 0
            self._grace_start_offset = None
            return GuardTransition.NONE

        if analysis.decision in (
            GuardDecision.UNCERTAIN,
            GuardDecision.INSUFFICIENT_SPEECH,
        ):
            self._missing_run = 0
            self._grace_start_offset = None
            return GuardTransition.NONE

        if analysis.decision is not GuardDecision.NON_TARGET:
            return GuardTransition.NONE

        if self._grace_start_offset is None:
            self._grace_start_offset = analysis.end_offset
            self._missing_run = 1
            return GuardTransition.NONE

        self._missing_run += 1
        if (
            analysis.end_offset - self._grace_start_offset
            >= self._config.target_end_grace_bytes
            and self._missing_run >= self._config.end_confirmations
        ):
            self._state = GuardState.TARGET_ENDED
            return GuardTransition.TARGET_ENDED

        return GuardTransition.NONE
