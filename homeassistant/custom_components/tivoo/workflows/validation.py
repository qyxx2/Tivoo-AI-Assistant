"""Deterministic candidate validation; no LLM, compiler, service or speech calls."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import TemplateError
from homeassistant.helpers.template import Template

from .catalog import CapabilityCatalog
from .models import WorkflowDefinitionV1, _thaw_json

# Gates refer exactly to the B0 evidence, never to invented executor readiness.
_STEP_GATES = {
    "set_variable": "HA-SCRIPT-03",
    "template": "HA-SCRIPT-03",
    "condition": "HA-SCRIPT-03",
    "choose": "HA-SCRIPT-03",
    "delay": "HA-SCRIPT-04",
    "wait_state": "HA-SCRIPT-04",
    "wait_template": "HA-SCRIPT-04",
    "repeat": "HA-SCRIPT-05",
    "parallel": "HA-SCRIPT-06",
    "return": "HA-SCRIPT-08",
    "announce": "announcement_owner_arbitration",
}


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    path: str


@dataclass(frozen=True)
class ValidationResult:
    status: str
    candidate: WorkflowDefinitionV1 | None
    issues: tuple[ValidationIssue, ...] = ()
    warnings: tuple[str, ...] = ()


class WorkflowValidator:
    """Validate schema → binding identity/current facts → executor policy.

    ``ready`` here is pre-compilation validation only. B5 must validate generated
    HA Script actions before any runtime admission; B4 never enables execution.
    """

    def __init__(self, hass: HomeAssistant, catalog: CapabilityCatalog) -> None:
        self.hass = hass
        self.catalog = catalog

    async def async_validate(self, candidate: Any, *, mode: str) -> ValidationResult:
        if mode not in {"create", "revise", "enable", "run", "copy"}:
            raise ValueError("Unsupported validation mode")
        try:
            data = (
                candidate.as_dict()
                if isinstance(candidate, WorkflowDefinitionV1)
                else deepcopy(candidate)
            )
            if isinstance(data, Mapping) and isinstance(data.get("trigger"), Mapping):
                trigger = data["trigger"]
                if trigger.get("type") in {
                    "once_at",
                    "time_daily",
                    "time_weekly",
                    "interval",
                } and not trigger.get("timezone"):
                    if mode == "run":
                        raise ValueError("Committed time trigger must pin timezone")
                    trigger["timezone"] = self.hass.config.time_zone
            checked = WorkflowDefinitionV1.from_dict(data)
            self._templates(data["steps"])
        except (ValueError, TypeError, KeyError, RecursionError, TemplateError):
            return ValidationResult(
                "invalid",
                None,
                (ValidationIssue("schema_or_template_invalid", "definition"),),
            )
        if checked.lifecycle == "invalid":
            return ValidationResult(
                "invalid", checked, (ValidationIssue("lifecycle_invalid", "lifecycle"),)
            )
        issues: list[ValidationIssue] = []
        severity = "ready"
        warnings: list[str] = []

        def add(code: str, path: str, status: str) -> None:
            nonlocal severity
            issues.append(ValidationIssue(code, path))
            if {"ready": 0, "degraded": 1, "blocked": 2, "invalid": 3}[status] > {
                "ready": 0,
                "degraded": 1,
                "blocked": 2,
                "invalid": 3,
            }[severity]:
                severity = status

        bindings = {
            binding.binding_id: binding for binding in checked.capability_bindings
        }
        current = {}
        for binding in checked.capability_bindings:
            path = f"bindings.{binding.binding_id}"
            try:
                record = await self.catalog.async_get_schema(binding.capability_id)
            except Exception:  # noqa: BLE001 - dependency faults cannot imply readiness
                add("catalog_unavailable", path, "blocked")
                current[binding.binding_id] = None
                continue
            current[binding.binding_id] = record
            if record is None:
                add("binding_missing", path, "degraded")
                continue
            if (
                binding.binding_key,
                binding.executor_id,
                binding.kind,
                binding.side_effect_class,
                binding.credential_refs,
            ) != (
                record.binding_key,
                record.executor_id,
                record.kind,
                record.side_effect_class,
                record.credential_refs,
            ):
                add("binding_identity_mismatch", path, "invalid")
            if (binding.input_schema_hash, binding.output_schema_hash) != (
                record.input_schema_hash,
                record.output_schema_hash,
            ):
                add("schema_drift", path, "degraded")
            if str(binding.capability_revision) != str(record.revision):
                add("revision_drift", path, "degraded")
            for code in record.issues:
                add(code, path, record.status)
            warnings.extend(record.warnings)
            if binding.verification is not None and (
                record.qualification is None
                or binding.verification.get("mode")
                not in record.qualification.postcondition_modes
            ):
                add("postcondition_unqualified", path, "blocked")

        def reference(binding_id: str, expected_kind: str, path: str) -> None:
            binding = bindings.get(binding_id)
            if binding is None or binding.kind != expected_kind:
                add("binding_reference_invalid", path, "invalid")

        if checked.trigger.type == "state":
            reference(checked.trigger.data["entity_binding_id"], "ha_state", "trigger")
        required = {"HA-SCRIPT-01"}
        for step in self._steps(checked.steps):
            path = f"steps.{step.step_id}"
            if gate := _STEP_GATES.get(step.type):
                required.add(gate)
            if step.type in {"delay", "wait_state", "wait_template"}:
                required.add("HA-SCRIPT-02")
            if step.type in {
                "read_state",
                "connector_call",
                "code_asset",
                "subworkflow",
            }:
                required.add("HA-SCRIPT-08")
            if step.type in {"read_state", "wait_state"}:
                reference(step.data["entity_binding_id"], "ha_state", path)
            elif step.type == "ha_service":
                binding_id = step.data["service_binding_id"]
                reference(binding_id, "ha_service", path)
                for target in step.data["target_binding_ids"]:
                    reference(target, "ha_state", path)
                record = current.get(binding_id)
                if record is not None and record.kind == "ha_service":
                    service_data = _thaw_json(step.data["data"])
                    if set(service_data) & {
                        "entity_id",
                        "device_id",
                        "area_id",
                        "floor_id",
                        "label_id",
                        "target",
                    }:
                        add("unbound_service_target", path, "invalid")
                    targets = [
                        bindings[target].binding_key
                        for target in step.data["target_binding_ids"]
                        if target in bindings
                    ]
                    if targets:
                        service_data["entity_id"] = (
                            targets[0] if len(targets) == 1 else targets
                        )
                    if not self.catalog.bindings.validate_service_data(
                        record.binding_key, service_data
                    ):
                        add("service_data_invalid", path, "invalid")
            elif step.type in {"connector_call", "code_asset", "subworkflow"}:
                reference(
                    step.data["capability_binding_id"],
                    {
                        "connector_call": "connector",
                        "code_asset": "code_asset",
                        "subworkflow": "subworkflow",
                    }[step.type],
                    path,
                )
                record = current.get(step.data["capability_binding_id"])
                if record is not None:
                    if record.input_validator is None:
                        if record.input_schema:
                            add("capability_schema_unavailable", path, "blocked")
                    else:
                        try:
                            record.input_validator(
                                _thaw_json(step.data.get("args", {}))
                            )
                        except vol.Invalid:
                            add("capability_args_invalid", path, "invalid")
                        except Exception:  # noqa: BLE001 - adapter faults fail closed
                            add("capability_schema_unavailable", path, "blocked")
        for gate in sorted(required):
            errors, gate_warnings = self.catalog.manifest.check(gate)
            for code in errors:
                add(code, gate, "blocked")
            warnings.extend(gate_warnings)
        return ValidationResult(
            severity, checked, tuple(issues), tuple(dict.fromkeys(warnings))
        )

    def _templates(self, value: Any) -> None:
        if isinstance(value, str):
            Template(value, self.hass).ensure_valid()
        elif isinstance(value, Mapping):
            for key, item in value.items():
                self._templates(key)
                self._templates(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self._templates(item)

    @staticmethod
    def _steps(steps: Any):
        for step in steps:
            yield step
            yield from WorkflowValidator._steps(step.child_steps())
