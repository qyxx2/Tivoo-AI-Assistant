"""Pure data models for Wake-Anchored Target Activity Guard."""

from dataclasses import dataclass
from enum import StrEnum


class GuardDecision(StrEnum):
    """Speaker-analysis decision for one ingress window."""

    TARGET = "target"
    NON_TARGET = "non_target"
    UNCERTAIN = "uncertain"
    INSUFFICIENT_SPEECH = "insufficient_speech"
    DEGRADED = "degraded"


class GuardState(StrEnum):
    """Per-session Wake-Anchored Target Activity Guard state."""

    WAIT_ANCHOR = "wait_anchor"
    WAIT_TARGET = "wait_target"
    TARGET_ACTIVE = "target_active"
    TARGET_GRACE = "target_grace"
    TARGET_ENDED = "target_ended"
    NO_TARGET = "no_target"
    FALLBACK = "fallback"


class GuardTransition(StrEnum):
    """Side-effect-free transition emitted by the state machine."""

    NONE = "none"
    TARGET_CONFIRMED = "target_confirmed"
    TARGET_ENDED = "target_ended"
    NO_TARGET = "no_target"
    FALLBACK = "fallback"


@dataclass(frozen=True, slots=True)
class SpeakerAnalysis:
    """One speaker decision with ingress byte offsets."""

    decision: GuardDecision
    start_offset: int
    end_offset: int
    score: float | None = None
    reason: str | None = None
    inference_ms: int | None = None


@dataclass(frozen=True, slots=True)
class TargetSpeakerStateConfig:
    """Empirical state parameters supplied by the runtime."""

    target_confirmations: int
    end_confirmations: int
    target_end_grace_bytes: int
