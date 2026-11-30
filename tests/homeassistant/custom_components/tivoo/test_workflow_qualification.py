"""Qualification contracts for autonomous workflow B0."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.tivoo.workflows.models import (
    BuilderCapabilityManifestV1,
    EnvironmentFingerprint,
    QualificationRecord,
    QualificationStatus,
    RuntimeExecutorManifestV1,
)
from custom_components.tivoo.workflows.qualification import (
    QUALIFICATION_PATH_ENV,
    async_load_qualification,
    qualification_invalidated,
)


def _fingerprint(**components: str) -> EnvironmentFingerprint:
    return EnvironmentFingerprint(components=components)


def _record(
    capability_id: str,
    status: QualificationStatus,
    fingerprint: EnvironmentFingerprint,
) -> QualificationRecord:
    return QualificationRecord(
        capability_id=capability_id,
        status=status,
        version="1",
        limitations=(),
        evidence_refs=("evidence://test",),
        validated_at="2026-11-30T11:00:00Z",
        environment_fingerprint=fingerprint,
    )


def test_status_serializes_as_contract_value_and_round_trips():
    record = _record(
        "ha_script.basic",
        QualificationStatus.VERIFIED,
        _fingerprint(ha_core="2026.11.0"),
    )

    payload = record.as_dict()

    assert payload["status"] == "verified"
    assert QualificationRecord.from_dict(payload) == record


def test_fingerprint_change_only_invalidates_record_dependencies():
    record = _record(
        "ha_script.basic",
        QualificationStatus.VERIFIED,
        _fingerprint(ha_core="2026.11.0"),
    )

    assert not qualification_invalidated(
        record,
        _fingerprint(ha_core="2026.11.0", qwen_bridge="new"),
    )
    assert qualification_invalidated(
        record,
        _fingerprint(ha_core="2026.12.0", qwen_bridge="same"),
    )


@pytest.mark.parametrize(
    ("status", "usable"),
    [
        (QualificationStatus.VERIFIED, True),
        (QualificationStatus.DEGRADED, True),
        (QualificationStatus.UNVERIFIED, False),
        (QualificationStatus.UNAVAILABLE, False),
    ],
)
def test_unverified_and_unavailable_are_not_usable(status, usable):
    record = _record("candidate", status, _fingerprint(ha_core="2026.11.0"))

    assert record.is_usable is usable


def test_manifests_return_exact_records_without_promoting_status():
    runtime_record = _record(
        "ha_script.basic",
        QualificationStatus.UNVERIFIED,
        _fingerprint(ha_core="2026.11.0"),
    )
    builder_record = _record(
        "builder.shell",
        QualificationStatus.UNAVAILABLE,
        _fingerprint(builder_environment="missing"),
    )

    runtime = RuntimeExecutorManifestV1((runtime_record,))
    builder = BuilderCapabilityManifestV1((builder_record,))

    assert runtime.get("ha_script.basic") is runtime_record
    assert builder.get("builder.shell") is builder_record
    assert runtime.get("missing") is None
    assert not runtime.get("ha_script.basic").is_usable


async def test_loader_reads_probe_bundle_and_invalidates_only_changed_records(
    hass, tmp_path, monkeypatch
):
    evidence = {
        "schema_version": 1,
        "runtime": [
            _record(
                "ha_script.basic",
                QualificationStatus.VERIFIED,
                _fingerprint(ha_core="0.0-test"),
            ).as_dict(),
            _record(
                "qwen.async_run_text",
                QualificationStatus.UNVERIFIED,
                _fingerprint(qwen_bridge="fixture"),
            ).as_dict(),
        ],
        "builder": [
            _record(
                "builder.container",
                QualificationStatus.UNAVAILABLE,
                _fingerprint(builder_environment="missing"),
            ).as_dict()
        ],
    }
    path = tmp_path / "qualification.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    monkeypatch.setenv(QUALIFICATION_PATH_ENV, str(path))

    bundle = await async_load_qualification(hass)

    assert bundle.runtime.get("ha_script.basic").status is QualificationStatus.UNVERIFIED
    assert "environment_changed" in bundle.runtime.get("ha_script.basic").limitations
    assert bundle.runtime.get("qwen.async_run_text").status is QualificationStatus.UNVERIFIED
    assert bundle.builder.get("builder.container").status is QualificationStatus.UNAVAILABLE


async def test_canonical_bundle_is_the_single_loader_input_for_post_b0_facts(
    hass, monkeypatch
):
    root = Path(__file__).resolve().parents[4]
    path = (
        root
        / "docs"
        / "superpowers"
        / "reports"
        / "evidence"
        / "autonomous-workflow-qualification.json"
    )
    monkeypatch.setenv(QUALIFICATION_PATH_ENV, str(path))

    bundle = await async_load_qualification(hass)

    assert bundle.runtime.get("registry.persistence.os_replace").status is (
        QualificationStatus.VERIFIED
    )
    assert bundle.runtime.get("ha.scheduler.local_time").status is (
        QualificationStatus.VERIFIED
    )
    assert bundle.runtime.get("user_context_readonly_bridge").status is (
        QualificationStatus.VERIFIED
    )
    assert bundle.runtime.get("announcement_tool_disabled").status is (
        QualificationStatus.UNAVAILABLE
    )
    assert bundle.runtime.get("announcement_verbatim").status is (
        QualificationStatus.UNAVAILABLE
    )
    assert bundle.runtime.get("deterministic_tts").status is (
        QualificationStatus.UNVERIFIED
    )
    assert bundle.builder.get("reasoning.provider.chat_completions").status is (
        QualificationStatus.VERIFIED
    )
    assert bundle.builder.get("reasoning.provider.runtime_binding").status is (
        QualificationStatus.UNVERIFIED
    )
    assert bundle.builder.get("builder.skill.using-superpowers").status is (
        QualificationStatus.UNVERIFIED
    )
    assert bundle.builder.get("builder.container").status is (
        QualificationStatus.UNAVAILABLE
    )


def test_probe_cli_emits_all_script_gates_and_non_promoted_builder(tmp_path):
    import os
    import subprocess
    import sys

    output = tmp_path / "probe.json"
    root = Path(__file__).resolve().parents[4]
    script = root / "scripts" / "probe-autonomous-workflow-baseline.py"
    env = {**os.environ, "PYTHONPATH": str(root / "homeassistant")}
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "--output",
            str(output),
            "--integration-root",
            str(root / "homeassistant" / "custom_components" / "tivoo"),
            "--builder-observation",
            "docker ps: no builder candidate observed",
        ],
        cwd=root,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert {gate["gate_id"] for gate in payload["script_gates"]} == {
        f"HA-SCRIPT-{number:02d}" for number in range(1, 11)
    }
    assert payload["admin_websocket"]["require_admin_api"] == "require_admin"
    assert payload["qwen"]["async_run_text"]["status"] in {
        "verified",
        "unverified",
    }
    assert payload["builder"][0]["status"] == "unverified"
    assert all(
        gate.get("evidence_ref")
        for gate in payload["script_gates"]
        if gate["status"] == "verified"
    )
    assert payload["admin_websocket"]["status"] == "verified"
    assert payload["admin_websocket"].get("evidence_ref")
    assert all(
        item.get("evidence_ref")
        for item in payload["qwen"].values()
        if item["status"] == "verified"
    )
    assert {
        payload["qwen"][name]["status"]
        for name in (
            "text_to_pcm_playback",
            "tool_disable",
            "verbatim",
            "owner_arbitration",
            "user_context",
        )
    } == {"unverified"}
    gate_07 = next(
        gate for gate in payload["script_gates"] if gate["gate_id"] == "HA-SCRIPT-07"
    )
    assert gate_07["details"]["target_observed"] is True
