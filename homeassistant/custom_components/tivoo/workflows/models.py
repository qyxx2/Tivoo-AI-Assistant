"""Qualification models for autonomous workflow capabilities."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
import hashlib
import importlib.metadata
import math
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Iterable, Mapping
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class QualificationStatus(StrEnum):
    """Qualification result accepted by the workflow contracts."""

    VERIFIED = "verified"
    DEGRADED = "degraded"
    UNVERIFIED = "unverified"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class EnvironmentFingerprint:
    """Versioned inputs that a qualification record actually depends on."""

    components: Mapping[str, str]

    @classmethod
    def from_hass(cls, hass: Any) -> "EnvironmentFingerprint":
        """Build the current HA/Tivoo fingerprint without probing behavior."""
        del hass
        package_dir = Path(__file__).resolve().parents[1]
        qwen_path = package_dir / "qwen_realtime.py"
        return cls(
            components={
                "ha_core": importlib.metadata.version("homeassistant"),
                "tivoo_integration": _tree_digest(package_dir),
                "qwen_bridge": _file_digest(qwen_path),
            }
        )

    def as_dict(self) -> dict[str, str]:
        return dict(sorted(self.components.items()))

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "EnvironmentFingerprint":
        return cls(components={str(k): str(v) for k, v in payload.items()})


@dataclass(frozen=True)
class QualificationRecord:
    capability_id: str
    status: QualificationStatus
    version: str
    limitations: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    validated_at: str
    environment_fingerprint: EnvironmentFingerprint

    @property
    def is_usable(self) -> bool:
        return self.status in {
            QualificationStatus.VERIFIED,
            QualificationStatus.DEGRADED,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "status": self.status.value,
            "version": self.version,
            "limitations": list(self.limitations),
            "evidence_refs": list(self.evidence_refs),
            "validated_at": self.validated_at,
            "environment_fingerprint": self.environment_fingerprint.as_dict(),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "QualificationRecord":
        return cls(
            capability_id=str(payload["capability_id"]),
            status=QualificationStatus(str(payload["status"])),
            version=str(payload.get("version", "")),
            limitations=tuple(str(v) for v in payload.get("limitations", ())),
            evidence_refs=tuple(str(v) for v in payload.get("evidence_refs", ())),
            validated_at=str(payload.get("validated_at", "")),
            environment_fingerprint=EnvironmentFingerprint.from_dict(
                payload.get("environment_fingerprint", {})
            ),
        )

    def invalidated(self) -> "QualificationRecord":
        if not self.is_usable:
            return self
        limitations = self.limitations
        if "environment_changed" not in limitations:
            limitations = (*limitations, "environment_changed")
        return replace(
            self,
            status=QualificationStatus.UNVERIFIED,
            limitations=limitations,
        )


class _QualificationManifest:
    def __init__(self, records: Iterable[QualificationRecord] = ()) -> None:
        self._records = {record.capability_id: record for record in records}

    def get(self, capability_id: str) -> QualificationRecord | None:
        return self._records.get(capability_id)

    def values(self) -> tuple[QualificationRecord, ...]:
        return tuple(self._records.values())


class RuntimeExecutorManifestV1(_QualificationManifest):
    """Qualification facts for runtime executors."""


class BuilderCapabilityManifestV1(_QualificationManifest):
    """Qualification facts for the future Builder environment."""


@dataclass(frozen=True)
class QualificationBundle:
    runtime: RuntimeExecutorManifestV1
    builder: BuilderCapabilityManifestV1
    current_fingerprint: EnvironmentFingerprint


def _file_digest(path: Path) -> str:
    if not path.is_file():
        return "missing"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts or "workflows" in path.parts:
            continue
        digest.update(str(path.relative_to(root)).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


# Workflow V1 value model -----------------------------------------------------

_WORKFLOW_SCHEMA_VERSION = 1
_REGISTRY_SCHEMA_VERSION = 1
_TRIGGER_TYPES = frozenset(
    {"manual", "once_at", "time_daily", "time_weekly", "interval", "state", "event"}
)
_STEP_TYPES = frozenset(
    {
        "ha_service",
        "read_state",
        "set_variable",
        "template",
        "condition",
        "choose",
        "delay",
        "wait_state",
        "wait_template",
        "repeat",
        "parallel",
        "connector_call",
        "code_asset",
        "subworkflow",
        "announce",
        "return",
    }
)
_CONTROL_FLOW_TYPES = frozenset({"choose", "repeat", "parallel"})
_RESERVED_VAR_PREFIXES = (
    "tivoo_run",
    "tivoo_workflow",
    "tivoo_trigger",
    "tivoo_parent",
)
_VARIABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_LOCAL_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")


def _freeze_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze_json(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item) for item in value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON number must be finite")
        return value
    raise ValueError(f"Unsupported JSON value: {type(value).__name__}")


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be an object")
    return value


def _require_sequence(value: Any, label: str) -> tuple[Any, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be an array")
    return tuple(value)


def _require_string(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise ValueError(f"{label} must be a string")
    return value


def _require_int(
    value: Any,
    label: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{label} is below minimum")
    if maximum is not None and value > maximum:
        raise ValueError(f"{label} exceeds maximum")
    return value


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be a boolean")
    return value


def _validate_uuid(value: Any, label: str) -> str:
    text = _require_string(value, label)
    try:
        parsed = UUID(text)
    except (ValueError, AttributeError) as err:
        raise ValueError(f"{label} must be a UUID") from err
    if parsed.version != 4:
        raise ValueError(f"{label} must be UUID4")
    return text


def _parse_timestamp(value: Any, label: str, *, require_utc: bool) -> datetime:
    text = _require_string(value, label)
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as err:
        raise ValueError(f"{label} must be ISO-8601") from err
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must include timezone")
    if require_utc and parsed.utcoffset() != timedelta(0):
        raise ValueError(f"{label} must be UTC")
    return parsed


def _validate_utc_timestamp(value: Any, label: str) -> str:
    _parse_timestamp(value, label, require_utc=True)
    return str(value)


def _validate_iana_timezone(value: Any, label: str = "timezone") -> str:
    text = _require_string(value, label)
    try:
        ZoneInfo(text)
    except ZoneInfoNotFoundError as err:
        raise ValueError(f"{label} must be a valid IANA timezone") from err
    return text


def _validate_variable_name(value: Any, label: str) -> str:
    text = _require_string(value, label)
    if not _VARIABLE_RE.fullmatch(text):
        raise ValueError(f"{label} must be a valid variable name")
    if any(text.startswith(prefix) for prefix in _RESERVED_VAR_PREFIXES):
        raise ValueError(f"{label} uses a reserved variable prefix")
    return text


def _reject_extra_keys(payload: Mapping[str, Any], allowed: set[str], label: str) -> None:
    extras = set(payload) - allowed
    if extras:
        raise ValueError(f"{label} has unsupported fields: {sorted(extras)}")


@dataclass(frozen=True)
class MutationMetaV1:
    origin: str
    request_id: str
    previous_revision: int | None
    source_turn_id: str | None
    task_session_id: str | None
    trace_id: str | None
    committed_at: str

    def __post_init__(self) -> None:
        if self.origin not in {"control_center", "voice", "migration", "internal"}:
            raise ValueError("Unsupported mutation origin")
        _validate_uuid(self.request_id, "request_id")
        if self.previous_revision is not None:
            _require_int(self.previous_revision, "previous_revision", minimum=1)
        if self.source_turn_id is not None:
            _require_string(self.source_turn_id, "source_turn_id")
        if self.task_session_id is not None:
            _validate_uuid(self.task_session_id, "task_session_id")
        if self.trace_id is not None:
            _validate_uuid(self.trace_id, "trace_id")
        _validate_utc_timestamp(self.committed_at, "committed_at")

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "MutationMetaV1":
        data = _require_mapping(payload, "mutation")
        required = {
            "origin",
            "request_id",
            "previous_revision",
            "source_turn_id",
            "task_session_id",
            "trace_id",
            "committed_at",
        }
        _reject_extra_keys(data, required, "mutation")
        missing = required - set(data)
        if missing:
            raise ValueError(f"mutation missing fields: {sorted(missing)}")
        return cls(
            origin=data["origin"],
            request_id=data["request_id"],
            previous_revision=data["previous_revision"],
            source_turn_id=data["source_turn_id"],
            task_session_id=data["task_session_id"],
            trace_id=data["trace_id"],
            committed_at=data["committed_at"],
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "request_id": self.request_id,
            "previous_revision": self.previous_revision,
            "source_turn_id": self.source_turn_id,
            "task_session_id": self.task_session_id,
            "trace_id": self.trace_id,
            "committed_at": self.committed_at,
        }


@dataclass(frozen=True)
class TriggerSpecV1:
    type: str
    catch_up_window_seconds: int = 0
    timezone: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.type not in _TRIGGER_TYPES:
            raise ValueError("Unsupported trigger type")
        _require_int(
            self.catch_up_window_seconds,
            "catch_up_window_seconds",
            minimum=0,
            maximum=3600,
        )
        object.__setattr__(self, "data", _freeze_json(self.data))
        time_types = {"once_at", "time_daily", "time_weekly", "interval"}
        if self.type in time_types:
            if self.timezone is None:
                raise ValueError("Time trigger requires timezone")
            _validate_iana_timezone(self.timezone)
        elif self.timezone is not None:
            raise ValueError(f"{self.type} trigger timezone must be null")
        self._validate_shape()

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "TriggerSpecV1":
        data = _require_mapping(payload, "trigger")
        trigger_type = data.get("type")
        common = {"type", "catch_up_window_seconds", "timezone"}
        variant = {
            "manual": set(),
            "once_at": {"at"},
            "time_daily": {"local_time"},
            "time_weekly": {"local_time", "weekdays"},
            "interval": {"every_seconds"},
            "state": {"entity_binding_id", "attribute", "from", "to", "for_seconds"},
            "event": {"event_type", "event_data_match"},
        }
        if trigger_type not in variant:
            raise ValueError("Unsupported trigger type")
        _reject_extra_keys(data, common | variant[str(trigger_type)], "trigger")
        return cls(
            type=trigger_type,
            catch_up_window_seconds=data.get("catch_up_window_seconds", 0),
            timezone=data.get("timezone"),
            data={key: value for key, value in data.items() if key not in common},
        )

    def _validate_shape(self) -> None:
        data = self.data
        if self.type == "manual":
            if data:
                raise ValueError("manual trigger has no variant fields")
            return
        if self.type == "once_at":
            _parse_timestamp(data.get("at"), "trigger.at", require_utc=False)
            return
        if self.type in {"time_daily", "time_weekly"}:
            local_time = _require_string(data.get("local_time"), "trigger.local_time")
            if not _LOCAL_TIME_RE.fullmatch(local_time):
                raise ValueError("trigger.local_time must be HH:MM[:SS]")
            if self.type == "time_weekly":
                weekdays = _require_sequence(data.get("weekdays"), "trigger.weekdays")
                if not weekdays:
                    raise ValueError("trigger.weekdays cannot be empty")
                checked = tuple(
                    _require_int(day, "trigger.weekday", minimum=1, maximum=7)
                    for day in weekdays
                )
                if len(set(checked)) != len(checked):
                    raise ValueError("trigger.weekdays must be unique")
            return
        if self.type == "interval":
            _require_int(
                data.get("every_seconds"),
                "trigger.every_seconds",
                minimum=60,
                maximum=2592000,
            )
            return
        if self.type == "state":
            _require_string(data.get("entity_binding_id"), "trigger.entity_binding_id")
            if data.get("attribute") is not None:
                _require_string(data.get("attribute"), "trigger.attribute")
            if data.get("from") is None and data.get("to") is None:
                raise ValueError("state trigger requires from or to")
            if data.get("for_seconds") is not None:
                _require_int(
                    data.get("for_seconds"),
                    "trigger.for_seconds",
                    minimum=0,
                    maximum=86400,
                )
            return
        _require_string(data.get("event_type"), "trigger.event_type")
        if data.get("event_data_match") is not None:
            _require_mapping(data.get("event_data_match"), "trigger.event_data_match")

    def as_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "catch_up_window_seconds": self.catch_up_window_seconds,
            "timezone": self.timezone,
            **_thaw_json(self.data),
        }


@dataclass(frozen=True)
class StepSpecV1:
    step_id: str
    type: str
    alias: str | None = None
    timeout_seconds: int | None = None
    continue_on_error: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)
    data: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text = _require_string(self.step_id, "step_id")
        if len(text) > 64:
            raise ValueError("step_id exceeds 64 characters")
        if self.type not in _STEP_TYPES:
            raise ValueError("Unsupported step type")
        if self.alias is not None:
            alias = _require_string(self.alias, "alias", allow_empty=True)
            if len(alias) > 120:
                raise ValueError("alias exceeds 120 characters")
        if self.timeout_seconds is not None:
            _require_int(
                self.timeout_seconds,
                "timeout_seconds",
                minimum=1,
                maximum=86400,
            )
        _require_bool(self.continue_on_error, "continue_on_error")
        metadata = _require_mapping(self.metadata, "metadata")
        if len(metadata) > 16:
            raise ValueError("metadata has more than 16 fields")
        object.__setattr__(self, "metadata", _freeze_json(metadata))
        object.__setattr__(self, "data", _freeze_json(self.data))
        self._validate_shape()

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "StepSpecV1":
        data = _require_mapping(payload, "step")
        step_type = data.get("type")
        common = {
            "step_id",
            "type",
            "alias",
            "timeout_seconds",
            "continue_on_error",
            "metadata",
        }
        variants: dict[str, set[str]] = {
            "ha_service": {"service_binding_id", "target_binding_ids", "data"},
            "read_state": {"entity_binding_id", "attribute", "result_var"},
            "set_variable": {"values"},
            "template": {"template", "result_var"},
            "condition": {"template"},
            "choose": {"choices", "default_steps"},
            "delay": {"seconds"},
            "wait_state": {"entity_binding_id", "attribute", "to", "continue_on_timeout"},
            "wait_template": {"template", "continue_on_timeout"},
            "repeat": {"mode", "body", "count", "items", "condition", "max_iterations"},
            "parallel": {"branches"},
            "connector_call": {"capability_binding_id", "args", "result_var"},
            "code_asset": {"capability_binding_id", "args", "result_var"},
            "subworkflow": {"capability_binding_id", "args", "result_var"},
            "announce": {"message", "mode"},
            "return": {"values"},
        }
        if step_type not in variants:
            raise ValueError("Unsupported step type")
        _reject_extra_keys(data, common | variants[str(step_type)], "step")
        return cls(
            step_id=data.get("step_id", ""),
            type=step_type,
            alias=data.get("alias"),
            timeout_seconds=data.get("timeout_seconds"),
            continue_on_error=data.get("continue_on_error", False),
            metadata=data.get("metadata", {}),
            data={key: value for key, value in data.items() if key not in common},
        )

    def _validate_result_var(self, key: str = "result_var") -> None:
        if self.data.get(key) is not None:
            _validate_variable_name(self.data.get(key), f"step.{key}")

    def _validate_shape(self) -> None:
        data = self.data
        if self.type == "ha_service":
            _require_string(data.get("service_binding_id"), "step.service_binding_id")
            for target in _require_sequence(
                data.get("target_binding_ids"), "step.target_binding_ids"
            ):
                _require_string(target, "step.target_binding_id")
            _require_mapping(data.get("data"), "step.data")
            return
        if self.type == "read_state":
            _require_string(data.get("entity_binding_id"), "step.entity_binding_id")
            if data.get("attribute") is not None:
                _require_string(data.get("attribute"), "step.attribute")
            _validate_variable_name(data.get("result_var"), "step.result_var")
            return
        if self.type == "set_variable":
            values = _require_mapping(data.get("values"), "step.values")
            for key in values:
                _validate_variable_name(key, "step.variable")
            return
        if self.type == "template":
            _require_string(data.get("template"), "step.template")
            _validate_variable_name(data.get("result_var"), "step.result_var")
            return
        if self.type == "condition":
            _require_string(data.get("template"), "step.template")
            return
        if self.type == "choose":
            choices = _require_sequence(data.get("choices"), "step.choices")
            if not 1 <= len(choices) <= 16:
                raise ValueError("choose requires 1..16 choices")
            for choice in choices:
                choice_data = _require_mapping(choice, "step.choice")
                _reject_extra_keys(choice_data, {"condition", "steps"}, "step.choice")
                _require_string(choice_data.get("condition"), "step.choice.condition")
                self._parse_child_sequence(choice_data.get("steps"), "step.choice.steps")
            self._parse_child_sequence(data.get("default_steps", ()), "step.default_steps")
            return
        if self.type == "delay":
            seconds = data.get("seconds")
            if isinstance(seconds, str):
                _require_string(seconds, "step.seconds")
            else:
                _require_int(seconds, "step.seconds", minimum=0, maximum=86400)
            return
        if self.type == "wait_state":
            _require_string(data.get("entity_binding_id"), "step.entity_binding_id")
            if data.get("attribute") is not None:
                _require_string(data.get("attribute"), "step.attribute")
            if "to" not in data:
                raise ValueError("wait_state requires to")
            if self.timeout_seconds is None:
                raise ValueError("wait_state requires timeout_seconds")
            _require_bool(data.get("continue_on_timeout"), "step.continue_on_timeout")
            return
        if self.type == "wait_template":
            _require_string(data.get("template"), "step.template")
            if self.timeout_seconds is None:
                raise ValueError("wait_template requires timeout_seconds")
            _require_bool(data.get("continue_on_timeout"), "step.continue_on_timeout")
            return
        if self.type == "repeat":
            mode = data.get("mode")
            if mode not in {"count", "for_each", "while", "until"}:
                raise ValueError("Unsupported repeat mode")
            self._parse_child_sequence(data.get("body"), "step.body")
            if mode == "count":
                count = data.get("count")
                if isinstance(count, str):
                    _require_string(count, "step.count")
                else:
                    _require_int(count, "step.count", minimum=0, maximum=100)
            elif mode == "for_each":
                items = data.get("items")
                if isinstance(items, str):
                    _require_string(items, "step.items")
                else:
                    if len(_require_sequence(items, "step.items")) > 100:
                        raise ValueError("repeat items exceed 100")
            else:
                _require_string(data.get("condition"), "step.condition")
                _require_int(
                    data.get("max_iterations"),
                    "step.max_iterations",
                    minimum=1,
                    maximum=100,
                )
            return
        if self.type == "parallel":
            branches = _require_sequence(data.get("branches"), "step.branches")
            if not 2 <= len(branches) <= 8:
                raise ValueError("parallel requires 2..8 branches")
            for branch in branches:
                self._parse_child_sequence(branch, "step.branch")
            return
        if self.type in {"connector_call", "code_asset", "subworkflow"}:
            _require_string(
                data.get("capability_binding_id"), "step.capability_binding_id"
            )
            if self.type in {"connector_call", "code_asset"}:
                _require_mapping(data.get("args"), "step.args")
            elif data.get("args") is not None:
                _require_mapping(data.get("args"), "step.args")
            self._validate_result_var()
            return
        if self.type == "announce":
            _require_string(data.get("message"), "step.message")
            if data.get("mode") not in {"natural", "verbatim"}:
                raise ValueError("Unsupported announce mode")
            return
        _require_mapping(data.get("values"), "step.values")

    @staticmethod
    def _parse_child_sequence(value: Any, label: str) -> tuple["StepSpecV1", ...]:
        return tuple(
            StepSpecV1.from_dict(_require_mapping(item, label))
            for item in _require_sequence(value, label)
        )

    def child_steps(self) -> tuple["StepSpecV1", ...]:
        data = self.data
        if self.type == "choose":
            children: list[StepSpecV1] = []
            for choice in _require_sequence(data.get("choices"), "step.choices"):
                children.extend(
                    self._parse_child_sequence(
                        _require_mapping(choice, "step.choice").get("steps"),
                        "step.choice.steps",
                    )
                )
            children.extend(
                self._parse_child_sequence(data.get("default_steps", ()), "step.default_steps")
            )
            return tuple(children)
        if self.type == "repeat":
            return self._parse_child_sequence(data.get("body"), "step.body")
        if self.type == "parallel":
            children = []
            for branch in _require_sequence(data.get("branches"), "step.branches"):
                children.extend(self._parse_child_sequence(branch, "step.branch"))
            return tuple(children)
        return ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "type": self.type,
            "alias": self.alias,
            "timeout_seconds": self.timeout_seconds,
            "continue_on_error": self.continue_on_error,
            "metadata": _thaw_json(self.metadata),
            **_thaw_json(self.data),
        }


@dataclass(frozen=True)
class OutputPolicyV1:
    terminal_notification: str = "failure_only"
    speech_mode: str = "natural"
    endpoint_policy: str = "default"
    include_result_fields: tuple[str, ...] = ()
    max_spoken_chars: int = 180

    def __post_init__(self) -> None:
        if self.terminal_notification not in {
            "none",
            "failure_only",
            "success_and_failure",
        }:
            raise ValueError("Unsupported terminal_notification")
        if self.speech_mode not in {"natural", "verbatim"}:
            raise ValueError("Unsupported speech_mode")
        if self.endpoint_policy != "default":
            raise ValueError("V1 endpoint_policy must be default")
        if len(self.include_result_fields) > 16:
            raise ValueError("include_result_fields exceeds 16")
        for field_name in self.include_result_fields:
            _require_string(field_name, "include_result_field")
        _require_int(
            self.max_spoken_chars,
            "max_spoken_chars",
            minimum=20,
            maximum=500,
        )

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "OutputPolicyV1":
        data = _require_mapping(payload, "output_policy")
        allowed = {
            "terminal_notification",
            "speech_mode",
            "endpoint_policy",
            "include_result_fields",
            "max_spoken_chars",
        }
        _reject_extra_keys(data, allowed, "output_policy")
        return cls(
            terminal_notification=data.get("terminal_notification", "failure_only"),
            speech_mode=data.get("speech_mode", "natural"),
            endpoint_policy=data.get("endpoint_policy", "default"),
            include_result_fields=tuple(
                _require_sequence(
                    data.get("include_result_fields", ()), "include_result_fields"
                )
            ),
            max_spoken_chars=data.get("max_spoken_chars", 180),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "terminal_notification": self.terminal_notification,
            "speech_mode": self.speech_mode,
            "endpoint_policy": self.endpoint_policy,
            "include_result_fields": list(self.include_result_fields),
            "max_spoken_chars": self.max_spoken_chars,
        }


@dataclass(frozen=True)
class CapabilityBindingV1:
    binding_id: str
    capability_id: str
    capability_revision: str | int
    kind: str
    executor_id: str
    binding_key: str
    input_schema_hash: str
    output_schema_hash: str | None
    credential_refs: tuple[str, ...]
    side_effect_class: str
    verification: Mapping[str, Any] | None
    bound_at: str

    def __post_init__(self) -> None:
        for label, value in (
            ("binding_id", self.binding_id),
            ("capability_id", self.capability_id),
            ("executor_id", self.executor_id),
            ("binding_key", self.binding_key),
            ("input_schema_hash", self.input_schema_hash),
        ):
            _require_string(value, label)
        if isinstance(self.capability_revision, bool) or not isinstance(
            self.capability_revision, (str, int)
        ):
            raise ValueError("capability_revision must be string or integer")
        if self.output_schema_hash is not None:
            _require_string(self.output_schema_hash, "output_schema_hash")
        if self.kind not in {
            "ha_service",
            "ha_state",
            "connector",
            "code_asset",
            "subworkflow",
            "announce",
        }:
            raise ValueError("Unsupported capability binding kind")
        if self.side_effect_class not in {
            "read_only",
            "reversible_device",
            "external_write",
            "destructive",
        }:
            raise ValueError("Unsupported side_effect_class")
        for ref in self.credential_refs:
            _require_string(ref, "credential_ref")
        if self.verification is not None:
            object.__setattr__(
                self,
                "verification",
                _freeze_json(_require_mapping(self.verification, "verification")),
            )
        _validate_utc_timestamp(self.bound_at, "bound_at")

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "CapabilityBindingV1":
        data = _require_mapping(payload, "capability_binding")
        required = {
            "binding_id",
            "capability_id",
            "capability_revision",
            "kind",
            "executor_id",
            "binding_key",
            "input_schema_hash",
            "output_schema_hash",
            "credential_refs",
            "side_effect_class",
            "verification",
            "bound_at",
        }
        _reject_extra_keys(data, required, "capability_binding")
        missing = required - set(data)
        if missing:
            raise ValueError(f"capability_binding missing fields: {sorted(missing)}")
        return cls(
            binding_id=data["binding_id"],
            capability_id=data["capability_id"],
            capability_revision=data["capability_revision"],
            kind=data["kind"],
            executor_id=data["executor_id"],
            binding_key=data["binding_key"],
            input_schema_hash=data["input_schema_hash"],
            output_schema_hash=data["output_schema_hash"],
            credential_refs=tuple(
                _require_sequence(data["credential_refs"], "credential_refs")
            ),
            side_effect_class=data["side_effect_class"],
            verification=data["verification"],
            bound_at=data["bound_at"],
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "binding_id": self.binding_id,
            "capability_id": self.capability_id,
            "capability_revision": self.capability_revision,
            "kind": self.kind,
            "executor_id": self.executor_id,
            "binding_key": self.binding_key,
            "input_schema_hash": self.input_schema_hash,
            "output_schema_hash": self.output_schema_hash,
            "credential_refs": list(self.credential_refs),
            "side_effect_class": self.side_effect_class,
            "verification": (
                None if self.verification is None else _thaw_json(self.verification)
            ),
            "bound_at": self.bound_at,
        }


@dataclass(frozen=True)
class WorkflowDefinitionV1:
    schema_version: int
    workflow_id: str
    revision: int
    name: str
    description: str
    enabled: bool
    lifecycle: str
    created_at: str
    updated_at: str
    created_by: str
    source_text: str | None
    trigger: TriggerSpecV1
    steps: tuple[StepSpecV1, ...]
    output_policy: OutputPolicyV1
    capability_bindings: tuple[CapabilityBindingV1, ...]
    missing_requirements: tuple[Mapping[str, Any], ...]
    mutation: MutationMetaV1

    def __post_init__(self) -> None:
        if self.schema_version != _WORKFLOW_SCHEMA_VERSION:
            raise ValueError("Unsupported workflow schema_version")
        _validate_uuid(self.workflow_id, "workflow_id")
        _require_int(self.revision, "revision", minimum=1)
        name = _require_string(self.name, "name")
        if len(name) > 120:
            raise ValueError("name exceeds 120 characters")
        description = _require_string(
            self.description, "description", allow_empty=True
        )
        if len(description) > 1000:
            raise ValueError("description exceeds 1000 characters")
        _require_bool(self.enabled, "enabled")
        if self.lifecycle not in {"active", "completed", "invalid"}:
            raise ValueError("Unsupported lifecycle")
        _validate_utc_timestamp(self.created_at, "created_at")
        _validate_utc_timestamp(self.updated_at, "updated_at")
        if self.created_by not in {
            "control_center",
            "voice",
            "deep_reasoner",
            "migration",
        }:
            raise ValueError("Unsupported created_by")
        if self.source_text is not None:
            source_text = _require_string(
                self.source_text, "source_text", allow_empty=True
            )
            if len(source_text) > 4000:
                raise ValueError("source_text exceeds 4000 characters")
        if not 1 <= len(self.steps) <= 128:
            raise ValueError("workflow requires 1..128 top-level steps")
        frozen_requirements = []
        for requirement in self.missing_requirements:
            frozen_requirements.append(
                _freeze_json(_require_mapping(requirement, "missing_requirement"))
            )
        object.__setattr__(self, "missing_requirements", tuple(frozen_requirements))
        binding_ids = [binding.binding_id for binding in self.capability_bindings]
        if len(set(binding_ids)) != len(binding_ids):
            raise ValueError("binding_id must be unique within workflow")
        self._validate_step_graph()

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "WorkflowDefinitionV1":
        data = _require_mapping(payload, "workflow")
        required = {
            "schema_version",
            "workflow_id",
            "revision",
            "name",
            "description",
            "enabled",
            "lifecycle",
            "created_at",
            "updated_at",
            "created_by",
            "source_text",
            "trigger",
            "steps",
            "output_policy",
            "capability_bindings",
            "missing_requirements",
            "mutation",
        }
        _reject_extra_keys(data, required, "workflow")
        missing = required - set(data)
        if missing:
            raise ValueError(f"workflow missing fields: {sorted(missing)}")
        return cls(
            schema_version=data["schema_version"],
            workflow_id=data["workflow_id"],
            revision=data["revision"],
            name=data["name"],
            description=data["description"],
            enabled=data["enabled"],
            lifecycle=data["lifecycle"],
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            created_by=data["created_by"],
            source_text=data["source_text"],
            trigger=TriggerSpecV1.from_dict(
                _require_mapping(data["trigger"], "trigger")
            ),
            steps=tuple(
                StepSpecV1.from_dict(_require_mapping(step, "step"))
                for step in _require_sequence(data["steps"], "steps")
            ),
            output_policy=OutputPolicyV1.from_dict(
                _require_mapping(data["output_policy"], "output_policy")
            ),
            capability_bindings=tuple(
                CapabilityBindingV1.from_dict(
                    _require_mapping(binding, "capability_binding")
                )
                for binding in _require_sequence(
                    data["capability_bindings"], "capability_bindings"
                )
            ),
            missing_requirements=tuple(
                _require_mapping(item, "missing_requirement")
                for item in _require_sequence(
                    data["missing_requirements"], "missing_requirements"
                )
            ),
            mutation=MutationMetaV1.from_dict(
                _require_mapping(data["mutation"], "mutation")
            ),
        )

    def _validate_step_graph(self) -> None:
        seen: set[str] = set()
        count = 0

        def visit(step: StepSpecV1, control_depth: int) -> None:
            nonlocal count
            count += 1
            if count > 256:
                raise ValueError("workflow exceeds 256 static step nodes")
            if step.step_id in seen:
                raise ValueError("step_id must be unique within workflow")
            seen.add(step.step_id)
            next_depth = control_depth + (1 if step.type in _CONTROL_FLOW_TYPES else 0)
            if next_depth > 16:
                raise ValueError("control-flow nesting exceeds 16")
            for child in step.child_steps():
                visit(child, next_depth)

        for step in self.steps:
            visit(step, 0)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "workflow_id": self.workflow_id,
            "revision": self.revision,
            "name": self.name,
            "description": self.description,
            "enabled": self.enabled,
            "lifecycle": self.lifecycle,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "created_by": self.created_by,
            "source_text": self.source_text,
            "trigger": self.trigger.as_dict(),
            "steps": [step.as_dict() for step in self.steps],
            "output_policy": self.output_policy.as_dict(),
            "capability_bindings": [
                binding.as_dict() for binding in self.capability_bindings
            ],
            "missing_requirements": [
                _thaw_json(requirement) for requirement in self.missing_requirements
            ],
            "mutation": self.mutation.as_dict(),
        }


def _validate_tombstone(key: str, payload: Mapping[str, Any]) -> None:
    _validate_uuid(key, "tombstone key")
    if payload.get("workflow_id") != key:
        raise ValueError("tombstone workflow_id must match key")
    _require_int(payload.get("deleted_revision"), "deleted_revision", minimum=1)
    _validate_utc_timestamp(payload.get("deleted_at"), "deleted_at")
    _validate_uuid(payload.get("request_id"), "tombstone request_id")
    _require_string(payload.get("name"), "tombstone name", allow_empty=True)


def _validate_receipt(key: str, payload: Mapping[str, Any]) -> None:
    _validate_uuid(key, "receipt request_id")
    if "created_at" in payload:
        _validate_utc_timestamp(payload.get("created_at"), "receipt.created_at")
    if payload.get("workflow_id") is not None:
        _validate_uuid(payload.get("workflow_id"), "receipt.workflow_id")
    if "operation" in payload:
        _require_string(payload.get("operation"), "receipt.operation")
    if "payload_hash" in payload:
        _require_string(payload.get("payload_hash"), "receipt.payload_hash")


@dataclass(frozen=True)
class RegistrySnapshotV1:
    registry_schema_version: int
    generation: int
    workflows: Mapping[str, WorkflowDefinitionV1]
    tombstones: Mapping[str, Mapping[str, Any]]
    recent_mutation_receipts: Mapping[str, Mapping[str, Any]]
    written_at: str

    def __post_init__(self) -> None:
        if self.registry_schema_version != _REGISTRY_SCHEMA_VERSION:
            raise ValueError("Unsupported registry_schema_version")
        _require_int(self.generation, "generation", minimum=0)
        _validate_utc_timestamp(self.written_at, "written_at")

        workflows: dict[str, WorkflowDefinitionV1] = {}
        for workflow_id, workflow in _require_mapping(
            self.workflows, "workflows"
        ).items():
            _validate_uuid(workflow_id, "workflow key")
            if not isinstance(workflow, WorkflowDefinitionV1):
                raise ValueError("workflows values must be WorkflowDefinitionV1")
            if workflow.workflow_id != workflow_id:
                raise ValueError("workflow key must match workflow_id")
            workflows[workflow_id] = workflow

        tombstones: dict[str, Mapping[str, Any]] = {}
        for workflow_id, tombstone in _require_mapping(
            self.tombstones, "tombstones"
        ).items():
            frozen = _freeze_json(_require_mapping(tombstone, "tombstone"))
            _validate_tombstone(workflow_id, frozen)
            tombstones[workflow_id] = frozen

        receipts: dict[str, Mapping[str, Any]] = {}
        for request_id, receipt in _require_mapping(
            self.recent_mutation_receipts, "recent_mutation_receipts"
        ).items():
            frozen = _freeze_json(_require_mapping(receipt, "mutation receipt"))
            _validate_receipt(request_id, frozen)
            receipts[request_id] = frozen

        object.__setattr__(self, "workflows", MappingProxyType(workflows))
        object.__setattr__(self, "tombstones", MappingProxyType(tombstones))
        object.__setattr__(
            self,
            "recent_mutation_receipts",
            MappingProxyType(receipts),
        )

    @classmethod
    def empty(cls) -> "RegistrySnapshotV1":
        return cls(
            registry_schema_version=_REGISTRY_SCHEMA_VERSION,
            generation=0,
            workflows={},
            tombstones={},
            recent_mutation_receipts={},
            written_at="1970-01-01T00:00:00Z",
        )

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "RegistrySnapshotV1":
        data = _require_mapping(payload, "registry")
        required = {
            "registry_schema_version",
            "generation",
            "workflows",
            "tombstones",
            "recent_mutation_receipts",
            "written_at",
        }
        _reject_extra_keys(data, required, "registry")
        missing = required - set(data)
        if missing:
            raise ValueError(f"registry missing fields: {sorted(missing)}")
        workflow_payloads = _require_mapping(data["workflows"], "workflows")
        return cls(
            registry_schema_version=data["registry_schema_version"],
            generation=data["generation"],
            workflows={
                workflow_id: WorkflowDefinitionV1.from_dict(
                    _require_mapping(workflow, "workflow")
                )
                for workflow_id, workflow in workflow_payloads.items()
            },
            tombstones={
                workflow_id: _require_mapping(tombstone, "tombstone")
                for workflow_id, tombstone in _require_mapping(
                    data["tombstones"], "tombstones"
                ).items()
            },
            recent_mutation_receipts={
                request_id: _require_mapping(receipt, "mutation receipt")
                for request_id, receipt in _require_mapping(
                    data["recent_mutation_receipts"], "recent_mutation_receipts"
                ).items()
            },
            written_at=data["written_at"],
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "registry_schema_version": self.registry_schema_version,
            "generation": self.generation,
            "workflows": {
                workflow_id: workflow.as_dict()
                for workflow_id, workflow in self.workflows.items()
            },
            "tombstones": {
                workflow_id: _thaw_json(tombstone)
                for workflow_id, tombstone in self.tombstones.items()
            },
            "recent_mutation_receipts": {
                request_id: _thaw_json(receipt)
                for request_id, receipt in self.recent_mutation_receipts.items()
            },
            "written_at": self.written_at,
        }
