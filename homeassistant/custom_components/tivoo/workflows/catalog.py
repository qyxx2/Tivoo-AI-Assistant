"""Read-only executor policy and live binding facts; no probes or execution.

Lookup keys are namespaced capability IDs (``ha_state:light.study``), while
binding_key stays the authority's stable ID (``light.study``). External sources
are injected by trusted owning executors, never by candidate/Builder input.
"""

from __future__ import annotations

import hashlib
import inspect
import itertools
import json
import marshal
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import voluptuous as vol
from homeassistant.const import (
    EVENT_SERVICE_REGISTERED,
    EVENT_SERVICE_REMOVED,
    EVENT_STATE_CHANGED,
)
from homeassistant.core import HomeAssistant, callback

from .models import (
    QualificationRecord,
    QualificationStatus,
    _freeze_json,
    _thaw_json,
)


def schema_hash(schema: Any) -> str:
    """Hash a JSON schema deterministically, independent of dictionary ordering."""
    return hashlib.sha256(
        json.dumps(
            _thaw_json(schema),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class ExecutorPolicy:
    """Explicit executable kinds, risks and understood non-blocking limitations.

    An unknown degraded limitation always blocks. A policy owner may allow a
    limitation only when its implementation enforces it for every advertised use.
    """

    kinds: tuple[str, ...]
    side_effect_classes: tuple[str, ...]
    allowed_limitations: tuple[str, ...] = ()
    input_schema: Mapping[str, Any] = field(default_factory=dict)
    output_schema: Mapping[str, Any] | None = None
    cancellation: str = "boundary_only"
    postcondition_modes: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuntimeExecutorRecord(QualificationRecord):
    """B0 qualification enriched by the trusted executor's machine policy."""

    kind: str = "ha_script"
    input_schema: Mapping[str, Any] = field(default_factory=dict)
    output_schema: Mapping[str, Any] | None = None
    cancellation: str = "unsupported"
    side_effect_classes: tuple[str, ...] = ()
    postcondition_modes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.cancellation not in {"supported", "boundary_only", "unsupported"}:
            raise ValueError("Unknown cancellation policy")
        object.__setattr__(self, "input_schema", _freeze_json(self.input_schema))
        if self.output_schema is not None:
            object.__setattr__(self, "output_schema", _freeze_json(self.output_schema))

    def as_dict(self) -> dict[str, Any]:
        return {
            **super().as_dict(),
            "executor_id": self.executor_id,
            "kind": self.kind,
            "input_schema": _thaw_json(self.input_schema),
            "output_schema": _thaw_json(self.output_schema),
            "cancellation": self.cancellation,
            "side_effect_classes": list(self.side_effect_classes),
            "postcondition_modes": list(self.postcondition_modes),
        }

    @property
    def executor_id(self) -> str:
        return self.capability_id


class RuntimeExecutorManifest:
    """Keep B0 evidence intact and apply deterministic executor policy."""

    def __init__(
        self,
        records: Iterable[QualificationRecord] = (),
        *,
        policies: Mapping[str, ExecutorPolicy] | None = None,
    ) -> None:
        self._policies = dict(policies or {})
        self._records = {}
        for record in records:
            policy = self._policies.get(record.capability_id)
            enriched = RuntimeExecutorRecord(
                **{
                    key: getattr(record, key)
                    for key in QualificationRecord.__dataclass_fields__
                },
                kind=policy.kinds[0] if policy and policy.kinds else "ha_script",
                input_schema=policy.input_schema if policy else {},
                output_schema=policy.output_schema if policy else None,
                cancellation=policy.cancellation if policy else "unsupported",
                side_effect_classes=policy.side_effect_classes if policy else (),
                postcondition_modes=policy.postcondition_modes if policy else (),
            )
            if record.capability_id in self._records:
                raise ValueError("Duplicate executor ID")
            self._records[record.capability_id] = enriched

    def get(self, executor_id: str) -> RuntimeExecutorRecord | None:
        return self._records.get(executor_id)

    def check(
        self,
        executor_id: str,
        *,
        kind: str | None = None,
        side_effect_class: str | None = None,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        record = self.get(executor_id)
        if record is None or not record.is_usable:
            return ("executor_unqualified",), ()
        policy = self._policies.get(executor_id)
        if kind is not None and (
            policy is None
            or kind not in policy.kinds
            or side_effect_class not in policy.side_effect_classes
        ):
            return ("executor_policy_denied",), ()
        if record.status == QualificationStatus.DEGRADED and (
            not record.limitations
            or policy is None
            or set(record.limitations) - set(policy.allowed_limitations)
        ):
            return ("executor_limitation_unhandled",), ()
        return (), record.limitations


@dataclass(frozen=True)
class BindingRecord:
    """A snapshot of one current authoritative object, never a secret value."""

    capability_id: str
    binding_key: str
    kind: str
    display_name: str
    executor_id: str
    revision: str | int | None
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any] | None = None
    status: str = "available"
    credential_refs: tuple[str, ...] = ()
    credential_availability: str = "not_required"
    side_effect_class: str = "read_only"
    observed_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    input_validator: Callable[[Mapping[str, Any]], Any] | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "input_schema", _freeze_json(self.input_schema))
        if self.output_schema is not None:
            object.__setattr__(self, "output_schema", _freeze_json(self.output_schema))
        if self.status not in {"available", "degraded", "unavailable"}:
            raise ValueError("Unknown binding status")
        if self.credential_availability not in {"not_required", "ready", "missing"}:
            raise ValueError("Unknown credential availability")

    @property
    def input_schema_hash(self) -> str:
        return schema_hash(self.input_schema)

    @property
    def output_schema_hash(self) -> str | None:
        return (
            schema_hash(self.output_schema) if self.output_schema is not None else None
        )


@dataclass(frozen=True)
class CapabilityRecord:
    binding: BindingRecord
    qualification: QualificationRecord | None
    status: str
    issues: tuple[str, ...]
    warnings: tuple[str, ...] = ()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.binding, name)


BindingSource = Callable[[str], Awaitable[BindingRecord | None]]


class RuntimeBindingCatalog:
    """Targeted HA lookups plus authoritative external providers; no polling.

    Search discovers HA IDs and IDs from trusted external search adapters.
    A source must refresh every selected ID before it can enter the result.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        registry: Any = None,
        sources: Mapping[str, BindingSource] | None = None,
        source_searches: Mapping[str, Callable[[str, int], Awaitable[Iterable[str]]]]
        | None = None,
    ) -> None:
        self.hass = hass
        self._registry = registry
        self._sources = dict(sources or {})
        self._source_searches = dict(source_searches or {})
        if set(self._source_searches) - set(self._sources):
            raise ValueError("Search source requires an authoritative lookup")
        if set(self._sources) - {"connector", "code_asset", "announce"}:
            raise ValueError("Unsupported binding source")
        self._cache: dict[str, BindingRecord] = {}
        self._unsubs = [
            hass.bus.async_listen(event_type, self._invalidate)
            for event_type in (
                EVENT_STATE_CHANGED,
                EVENT_SERVICE_REGISTERED,
                EVENT_SERVICE_REMOVED,
                "entity_registry_updated",
            )
        ]

    @property
    def cached_keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._cache))

    @callback
    def _invalidate(self, event: Any) -> None:
        if entity_id := event.data.get("entity_id"):
            self._cache.pop(f"ha_state:{entity_id}", None)
        elif (domain := event.data.get("domain")) and (
            service := event.data.get("service")
        ):
            self._cache.pop(f"ha_service:{domain}.{service}", None)
        else:
            self._cache.clear()

    @callback
    def async_close(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cache.clear()

    async def async_refresh_required(
        self, binding_keys: Iterable[str]
    ) -> dict[str, BindingRecord | None]:
        results = {}
        for key in dict.fromkeys(binding_keys):
            record = await self._read(key)
            self._cache.pop(key, None)
            if record is not None:
                self._cache[key] = record
            results[key] = record
        return results

    async def _read(self, key: str) -> BindingRecord | None:
        kind, separator, stable_id = key.partition(":")
        if not separator:
            raise ValueError("Binding lookup requires a namespaced capability ID")
        if kind == "ha_state":
            state = self.hass.states.get(stable_id)
            if state is None:
                return None
            # Attribute values are runtime facts, not schema or credentials.
            attributes = {
                name: type(value).__name__
                for name, value in state.attributes.items()
                if name != "friendly_name"
            }
            return BindingRecord(
                key,
                stable_id,
                kind,
                state.name,
                "HA-SCRIPT-08",
                "1",
                {"type": "object", "entity_id": stable_id},
                {"state": "string", "attributes": attributes},
                status="degraded"
                if state.state in {"unavailable", "unknown"}
                else "available",
            )
        if kind == "ha_service":
            domain, dot, service_name = stable_id.partition(".")
            service = (
                self.hass.services.async_services_internal()
                .get(domain, {})
                .get(service_name)
            )
            if not dot or service is None:
                return None
            try:
                shape = _schema_shape(service.schema)
            except ValueError:
                return BindingRecord(
                    key,
                    stable_id,
                    kind,
                    stable_id,
                    "HA-SCRIPT-07",
                    "1",
                    {"unsupported_schema": True},
                    status="unavailable",
                    side_effect_class="destructive",
                )
            return BindingRecord(
                key,
                stable_id,
                kind,
                stable_id,
                "HA-SCRIPT-07",
                "1",
                {
                    "type": "object",
                    "ha_schema": shape,
                    "response": str(service.supports_response),
                },
                side_effect_class="destructive",
            )
        if kind == "subworkflow" and self._registry is not None:
            workflow_id, sep, revision = stable_id.rpartition("@")
            if not sep or not revision.isdigit():
                return None
            workflow = self._registry.get(workflow_id)
            if workflow is None or str(workflow.revision) != revision:
                return None
            # Hash the pinned definition; no latest alias or automatic rebinding.
            return BindingRecord(
                key,
                stable_id,
                kind,
                workflow.name,
                "subworkflow",
                workflow.revision,
                {"type": "object", "definition_hash": schema_hash(workflow.as_dict())},
                status="unavailable"
                if workflow.lifecycle == "invalid"
                else "available",
                side_effect_class="external_write",
            )
        if source := self._sources.get(kind):
            record = await source(key)
            if record is not None and (
                record.capability_id != key or record.kind != kind
            ):
                raise ValueError("Authoritative source returned mismatched binding")
            return record
        return None

    async def async_search(
        self, query: str, kinds: Iterable[str] = (), limit: int = 20
    ) -> tuple[BindingRecord, ...]:
        kinds = _search_args(query, kinds, limit)
        keys = []
        query = query.casefold()
        if not kinds or "ha_state" in kinds:
            for state in self.hass.states.async_all():
                if query in f"{state.entity_id} {state.name}".casefold():
                    keys.append(f"ha_state:{state.entity_id}")
        if not kinds or "ha_service" in kinds:
            # Enumerate names only; serialize schemas only for selected results.
            for (
                domain,
                services,
            ) in self.hass.services.async_services_internal().items():
                for service in services:
                    if query in f"{domain}.{service}".casefold():
                        keys.append(f"ha_service:{domain}.{service}")
        if (not kinds or "subworkflow" in kinds) and self._registry is not None:
            for workflow in self._registry.snapshot.workflows.values():
                if query in f"{workflow.workflow_id} {workflow.name}".casefold():
                    keys.append(
                        f"subworkflow:{workflow.workflow_id}@{workflow.revision}"
                    )
        for kind, search in self._source_searches.items():
            if not kinds or kind in kinds:
                found = await search(query, limit)
                for key in itertools.islice(found, limit):
                    if not isinstance(key, str) or not key.startswith(f"{kind}:"):
                        raise ValueError(
                            "Search source returned mismatched capability ID"
                        )
                    keys.append(key)
        records = await self.async_refresh_required(sorted(set(keys))[:limit])
        return tuple(record for record in records.values() if record is not None)

    def validate_service_data(self, stable_id: str, data: Mapping[str, Any]) -> bool:
        """Use HA's pure validator; defer only errors at templated value paths.

        Missing required fields, invalid literal siblings and whole-object
        constraints cannot be excused by an unrelated template. The generated
        Script must validate rendered values again at runtime (B5).
        """
        domain, _, name = stable_id.partition(".")
        service = self.hass.services.async_services_internal().get(domain, {}).get(name)
        if service is None:
            return False
        if any(is_template_string(key) for key in data):
            return False
        try:
            if service.schema is not None:
                service.schema(_thaw_json(data))
        except vol.Invalid as err:
            for error in getattr(err, "errors", [err]):
                value = data
                if not error.path:
                    return False
                for part in error.path:
                    try:
                        value = value[part]
                    except (KeyError, IndexError, TypeError):
                        return False
                if not is_template_string(value):
                    return False
        return True


class CapabilityCatalog:
    """Compose policy with current binding/credential facts without registering capabilities."""

    def __init__(
        self, manifest: RuntimeExecutorManifest, bindings: RuntimeBindingCatalog
    ) -> None:
        self.manifest = manifest
        self.bindings = bindings

    def _compose(self, binding: BindingRecord) -> CapabilityRecord:
        issues, warnings = self.manifest.check(
            binding.executor_id,
            kind=binding.kind,
            side_effect_class=binding.side_effect_class,
        )
        if binding.status != "available":
            issues += ("binding_unavailable",)
        if binding.credential_availability == "missing" or (
            binding.credential_refs and binding.credential_availability != "ready"
        ):
            issues += ("missing_credential",)
        if binding.kind in {"code_asset", "subworkflow"} and binding.revision is None:
            issues += ("revision_missing",)
        status = (
            "blocked"
            if any(issue.startswith("executor_") for issue in issues)
            else ("degraded" if issues else "ready")
        )
        return CapabilityRecord(
            binding, self.manifest.get(binding.executor_id), status, issues, warnings
        )

    async def async_search(
        self, query: str, kinds: Iterable[str] = (), limit: int = 20
    ) -> tuple[CapabilityRecord, ...]:
        return tuple(
            self._compose(binding)
            for binding in await self.bindings.async_search(query, kinds, limit)
        )

    async def async_get_schema(self, capability_id: str) -> CapabilityRecord | None:
        binding = (await self.bindings.async_refresh_required([capability_id]))[
            capability_id
        ]
        return self._compose(binding) if binding is not None else None


def _search_args(query: str, kinds: Iterable[str], limit: int) -> tuple[str, ...]:
    kinds = tuple(kinds)
    if (
        not isinstance(query, str)
        or len(query) > 256
        or type(limit) is not int
        or not 1 <= limit <= 50
    ):
        raise ValueError("Invalid bounded catalog query")
    if set(kinds) - {
        "ha_state",
        "ha_service",
        "connector",
        "code_asset",
        "subworkflow",
        "announce",
    }:
        raise ValueError("Unsupported catalog kind")
    return kinds


def _schema_shape(value: Any, depth: int = 0) -> Any:
    """Describe the selected Voluptuous schema without memory-address reprs.

    Unsupported validators fail closed. Function bytecode/closure digests catch
    constraint changes without exposing their closed-over values or defaults.
    """
    if depth > 24:
        raise ValueError("Schema nesting exceeds limit")
    child = lambda item: _schema_shape(item, depth + 1)
    if value is None or type(value) in {str, int, float, bool}:
        return value
    if isinstance(value, vol.Schema):
        return {
            "schema": child(value.schema),
            "required": value.required,
            "extra": value.extra,
        }
    if isinstance(value, Mapping):
        entries = [
            {"key": child(key), "value": child(item)} for key, item in value.items()
        ]
        return sorted(entries, key=lambda item: json.dumps(item["key"], sort_keys=True))
    if isinstance(value, (list, tuple)):
        return [child(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(
            (child(item) for item in value),
            key=lambda item: json.dumps(item, sort_keys=True),
        )
    if isinstance(value, vol.Marker):
        if type(value) not in {
            vol.Marker,
            vol.Optional,
            vol.Required,
            vol.Exclusive,
            vol.Inclusive,
            vol.Remove,
        }:
            raise ValueError("Unsupported schema marker")
        return {
            "marker": type(value).__name__,
            "exclusion_group": getattr(value, "group_of_exclusion", None),
            "inclusion_group": getattr(value, "group_of_inclusion", None),
            "key": child(value.schema),
            "required": isinstance(value, vol.Required),
            "default_hash": None
            if value.default is vol.UNDEFINED
            else schema_hash(child(value.default)),
        }
    if isinstance(value, re.Pattern):
        return {"pattern": value.pattern, "flags": value.flags}
    if isinstance(value, type):
        return {"type": f"{value.__module__}.{value.__qualname__}"}
    if inspect.isfunction(value):
        return {
            "validator": f"{value.__module__}.{value.__qualname__}",
            "code_hash": hashlib.sha256(marshal.dumps(value.__code__)).hexdigest(),
            "closure_hash": schema_hash(
                [child(cell.cell_contents) for cell in (value.__closure__ or ())]
            ),
            "defaults_hash": schema_hash(child(value.__defaults__)),
        }
    if type(value).__module__.startswith("voluptuous") and hasattr(value, "__dict__"):
        return {
            "validator": type(value).__qualname__,
            "constraints": child(vars(value)),
        }
    raise ValueError("Unsupported HA service schema validator")


def is_template_string(value: Any) -> bool:
    return isinstance(value, str) and any(
        marker in value for marker in ("{{", "{%", "{#")
    )
