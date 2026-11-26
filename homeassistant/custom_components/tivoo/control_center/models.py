"""Immutable Control Center records with detached JSON-safe serialization."""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from math import isfinite
from types import MappingProxyType
from typing import Literal

TurnStatus = Literal["success", "failed", "cancelled", "interrupted"]
Route = Literal["local", "qwen", "unresolved"]
ResponseKind = Literal["action", "query", "sentence", "conversation", "none"]
Result = Literal["success", "failed", "partial", "unknown"]


def _freeze(value):
    """Copy containers so callers cannot mutate a frozen record indirectly."""
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("Record mapping keys must be strings")
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("Record numbers must be finite")
    if value is None or isinstance(value, (str, int, float, bool, _Record)):
        return value
    raise TypeError("Record values must be JSON-compatible or immutable records")


def _json_value(value):
    if isinstance(value, _Record):
        return value.to_dict()
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Mapping):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


class _Record:
    __slots__ = ()

    def to_dict(self) -> dict:
        """Return a fresh JSON-compatible tree, without exposing record state."""
        return {
            field.name: _json_value(getattr(self, field.name)) for field in fields(self)
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationEvent(_Record):
    """One user-readable event, relative to command speech start."""

    offset_ms: int | None
    kind: Literal["user", "local", "assistant", "tool", "error"]
    source: Literal["sherpa", "local", "qwen", "ha", "s3"]
    text: str
    result: Result | None = None
    tool_call_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolRecord(_Record):
    """An actual tool fact; unknown results and timings remain explicit."""

    tool_call_id: str
    source: Literal["local", "qwen"]
    internal_name: str
    display_text: str
    result: Result
    targets: tuple[str, ...] = ()
    duration_ms: int | None = None
    result_summary: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "targets", tuple(self.targets))


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnSummary(_Record):
    """One terminated utterance. All durations use the caller's monotonic clock."""

    turn_id: str
    session_id: str
    parent_turn_id: str | None
    is_followup: bool
    started_at: datetime | None
    route: Route
    response_kind: ResponseKind
    status: TurnStatus
    user_text: str
    assistant_text: str | None
    total_ms: int | None
    segments: Mapping[str, int]
    milestones: Mapping[str, object]
    events: tuple[ConversationEvent, ...]
    tools: tuple[ToolRecord, ...]
    failure: Mapping[str, str] | None = None
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.started_at is not None:
            if self.started_at.utcoffset() is None:
                raise ValueError("started_at must be timezone-aware")
            object.__setattr__(self, "started_at", self.started_at.astimezone(UTC))
        for name in ("segments", "milestones", "events", "tools", "failure"):
            object.__setattr__(self, name, _freeze(getattr(self, name)))


@dataclass(frozen=True, slots=True, kw_only=True)
class HealthItem(_Record):
    """One capability checked independently of other dependencies."""

    id: str
    status: Literal["ready", "degraded", "offline", "unknown"]
    summary: str
    checked_at: datetime
    details: Mapping[str, object]

    def __post_init__(self) -> None:
        if self.checked_at.utcoffset() is None:
            raise ValueError("checked_at must be timezone-aware")
        object.__setattr__(self, "checked_at", self.checked_at.astimezone(UTC))
        object.__setattr__(self, "details", _freeze(self.details))


@dataclass(frozen=True, slots=True, kw_only=True)
class TechnicalLogEntry(_Record):
    """One short project diagnostic, independent of conversation facts."""

    timestamp: datetime
    source: str
    level: str
    message: str
    turn_id: str | None = None

    def __post_init__(self) -> None:
        if self.timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        object.__setattr__(self, "timestamp", self.timestamp.astimezone(UTC))
