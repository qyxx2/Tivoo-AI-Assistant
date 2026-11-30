"""Qualification models for autonomous workflow capabilities."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
import hashlib
import importlib.metadata
from pathlib import Path
from typing import Any, Iterable, Mapping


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
