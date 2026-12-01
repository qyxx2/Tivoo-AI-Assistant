"""Load qualification evidence without promoting unverified capabilities."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .models import (
    BuilderCapabilityManifestV1,
    EnvironmentFingerprint,
    QualificationBundle,
    QualificationRecord,
    RuntimeExecutorManifestV1,
)

QUALIFICATION_PATH_ENV = "TIVOO_WORKFLOW_QUALIFICATION_PATH"
_DEFAULT_FILENAME = "tivoo_autonomous_workflow_qualification.json"


def qualification_invalidated(
    record: QualificationRecord,
    current_fingerprint: EnvironmentFingerprint,
) -> bool:
    """Return true when one of this record's declared dependencies changed."""
    current = current_fingerprint.components
    return any(
        current.get(component) != version
        for component, version in record.environment_fingerprint.components.items()
    )


async def async_load_qualification(hass: Any) -> QualificationBundle:
    """Load probe evidence and invalidate only records affected by this environment."""
    current = EnvironmentFingerprint.from_hass(hass)
    configured = os.environ.get(QUALIFICATION_PATH_ENV)
    path = Path(configured) if configured else Path(hass.config.path(_DEFAULT_FILENAME))
    if path.is_file():
        payload = await hass.async_add_executor_job(_read_payload, path)
    else:
        payload = {}

    runtime = _records(payload.get("runtime", ()), current)
    builder = _records(payload.get("builder", ()), current)
    return QualificationBundle(
        runtime=RuntimeExecutorManifestV1(runtime),
        builder=BuilderCapabilityManifestV1(builder),
        current_fingerprint=current,
    )


def _records(
    payloads: object,
    current: EnvironmentFingerprint,
) -> tuple[QualificationRecord, ...]:
    if not isinstance(payloads, list):
        return ()
    records = []
    for payload in payloads:
        if not isinstance(payload, Mapping):
            continue
        record = QualificationRecord.from_dict(payload)
        if qualification_invalidated(record, current):
            record = record.invalidated()
        records.append(record)
    return tuple(records)


def _read_payload(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Qualification evidence must be a JSON object")
    return payload


def qualification_records_from_builder_manifest(
    payload: Mapping[str, Any],
) -> tuple[QualificationRecord, ...]:
    """Flatten Builder Manifest records without changing their qualification state."""
    records: list[QualificationRecord] = []
    for section in ("tool_records", "skill_records", "provider_records"):
        values = payload.get(section, ())
        if not isinstance(values, list):
            continue
        for value in values:
            if not isinstance(value, Mapping) or not value.get("capability_id"):
                continue
            records.append(QualificationRecord.from_dict(value))
    return tuple(records)
