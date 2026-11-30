"""Atomic persistence boundary for the authoritative workflow registry."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from .models import RegistrySnapshotV1


class RegistryPersistenceAdapter:
    """Load and atomically replace the workflow registry snapshot."""

    def __init__(self, hass: Any) -> None:
        self._hass = hass
        self.path = Path(
            hass.config.path("tivoo", "control-center", "workflows", "registry.json")
        )

    async def async_load(self) -> RegistrySnapshotV1:
        """Load and validate the current snapshot without blocking the HA loop."""
        return await self._hass.async_add_executor_job(_load_snapshot, self.path)

    async def async_commit(self, next_snapshot: RegistrySnapshotV1) -> None:
        """Durably publish one already-validated snapshot or raise."""
        if not isinstance(next_snapshot, RegistrySnapshotV1):
            raise TypeError("next_snapshot must be RegistrySnapshotV1")
        await self._hass.async_add_executor_job(
            _atomic_commit,
            self.path,
            next_snapshot,
        )


def _load_snapshot(path: Path) -> RegistrySnapshotV1:
    if not path.is_file():
        return RegistrySnapshotV1.empty()
    payload = json.loads(path.read_text(encoding="utf-8"))
    return RegistrySnapshotV1.from_dict(payload)


def _atomic_commit(path: Path, snapshot: RegistrySnapshotV1) -> None:
    encoded = json.dumps(
        snapshot.as_dict(),
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f"{path.name}.tmp.{uuid4().hex}")

    try:
        with open(temp_path, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded)
            stream.flush()
        os.replace(temp_path, path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
