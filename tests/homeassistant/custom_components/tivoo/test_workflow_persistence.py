"""B1 contracts for atomic workflow registry persistence."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from custom_components.tivoo.workflows import models


WORKFLOW_ID = "11111111-1111-4111-8111-111111111111"
REQUEST_ID = "22222222-2222-4222-8222-222222222222"


@pytest.fixture(autouse=True)
def isolate_registry_config_dir(hass, tmp_path):
    """Give every persistence test its own HA config directory."""
    hass.config.config_dir = str(tmp_path)


def _workflow() -> models.WorkflowDefinitionV1:
    return models.WorkflowDefinitionV1.from_dict(
        {
            "schema_version": 1,
            "workflow_id": WORKFLOW_ID,
            "revision": 1,
            "name": "persisted",
            "description": "",
            "enabled": True,
            "lifecycle": "active",
            "created_at": "2026-11-30T12:00:00Z",
            "updated_at": "2026-11-30T12:00:00Z",
            "created_by": "control_center",
            "source_text": None,
            "trigger": {
                "type": "manual",
                "catch_up_window_seconds": 0,
                "timezone": None,
            },
            "steps": [
                {
                    "step_id": "return_result",
                    "type": "return",
                    "alias": None,
                    "timeout_seconds": None,
                    "continue_on_error": False,
                    "metadata": {},
                    "values": {"ok": True},
                }
            ],
            "output_policy": {
                "terminal_notification": "failure_only",
                "speech_mode": "natural",
                "endpoint_policy": "default",
                "include_result_fields": [],
                "max_spoken_chars": 180,
            },
            "capability_bindings": [],
            "missing_requirements": [],
            "mutation": {
                "origin": "control_center",
                "request_id": REQUEST_ID,
                "previous_revision": None,
                "source_turn_id": None,
                "task_session_id": None,
                "trace_id": None,
                "committed_at": "2026-11-30T12:00:00Z",
            },
        }
    )


def _snapshot(generation: int) -> models.RegistrySnapshotV1:
    workflow = _workflow()
    return models.RegistrySnapshotV1(
        registry_schema_version=1,
        generation=generation,
        workflows={workflow.workflow_id: workflow},
        tombstones={},
        recent_mutation_receipts={},
        written_at=f"2026-11-30T12:00:0{generation}Z",
    )


def _persistence_module():
    return importlib.import_module("custom_components.tivoo.workflows.persistence")


def test_b1_persistence_module_is_available():
    try:
        _persistence_module()
    except ModuleNotFoundError:
        pytest.fail("B1 RegistryPersistenceAdapter module is not implemented")


async def test_adapter_uses_contract_path_and_round_trips(hass):
    persistence = _persistence_module()
    adapter = persistence.RegistryPersistenceAdapter(hass)
    snapshot = _snapshot(1)

    assert adapter.path == Path(
        hass.config.path("tivoo", "control-center", "workflows", "registry.json")
    )

    await adapter.async_commit(snapshot)

    assert await adapter.async_load() == snapshot


async def test_missing_registry_loads_empty_snapshot(hass):
    persistence = _persistence_module()
    adapter = persistence.RegistryPersistenceAdapter(hass)

    snapshot = await adapter.async_load()

    assert snapshot.registry_schema_version == 1
    assert snapshot.generation == 0
    assert snapshot.workflows == {}
    assert snapshot.tombstones == {}
    assert snapshot.recent_mutation_receipts == {}


async def test_malformed_json_fails_closed(hass):
    persistence = _persistence_module()
    adapter = persistence.RegistryPersistenceAdapter(hass)
    adapter.path.parent.mkdir(parents=True, exist_ok=True)
    adapter.path.write_text("{bad json", encoding="utf-8")

    with pytest.raises((ValueError, json.JSONDecodeError)):
        await adapter.async_load()


async def test_commit_closes_temp_before_replace(hass, monkeypatch):
    persistence = _persistence_module()
    adapter = persistence.RegistryPersistenceAdapter(hass)
    events: list[str] = []

    class TrackingStream:
        def write(self, value):
            events.append("write")
            return len(value)

        def flush(self):
            events.append("flush")

        def close(self):
            events.append("close")

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self.close()
            return False

    monkeypatch.setattr(persistence, "open", lambda *args, **kwargs: TrackingStream(), raising=False)
    monkeypatch.setattr(
        persistence.os,
        "replace",
        lambda source, destination: events.append("replace"),
    )

    await adapter.async_commit(_snapshot(1))

    assert events == ["write", "flush", "close", "replace"]


@pytest.mark.parametrize("failure_point", ["encode", "write", "close", "replace"])
async def test_commit_failure_preserves_previous_loadable_snapshot(
    hass, monkeypatch, failure_point
):
    persistence = _persistence_module()
    adapter = persistence.RegistryPersistenceAdapter(hass)
    old_snapshot = _snapshot(1)
    await adapter.async_commit(old_snapshot)
    before = adapter.path.read_bytes()

    class FaultyStream:
        def write(self, value):
            if failure_point == "write":
                raise RuntimeError("injected write failure")
            return len(value)

        def flush(self):
            return None

        def close(self):
            if failure_point == "close":
                raise RuntimeError("injected close failure")

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self.close()
            return False

    def fail(*args, **kwargs):
        raise RuntimeError(f"injected {failure_point} failure")

    if failure_point == "encode":
        monkeypatch.setattr(persistence.json, "dumps", fail)
    elif failure_point in {"write", "close"}:
        monkeypatch.setattr(
            persistence,
            "open",
            lambda *args, **kwargs: FaultyStream(),
            raising=False,
        )
    else:
        monkeypatch.setattr(persistence.os, "replace", fail)

    with pytest.raises(RuntimeError):
        await adapter.async_commit(_snapshot(2))

    assert adapter.path.read_bytes() == before
    assert await adapter.async_load() == old_snapshot
