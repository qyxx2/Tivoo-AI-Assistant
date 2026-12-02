#!/usr/bin/env python3
"""Validate the frozen HA-native workflow B0 qualification evidence.

The live qualification is intentionally not re-run from this script. B0 used
read-only production probes plus a disposable same-version Home Assistant for
administrative CRUD. This validator makes the committed completion gate
repeatable without credentials or household side effects.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

DEFAULT_EVIDENCE = Path(
    "docs/superpowers/reports/evidence/ha-native-workflow-b0-qualification.json"
)


def _load_evidence(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise AssertionError(f"qualification evidence missing: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _assert_verified(evidence: dict[str, Any]) -> None:
    assert evidence["status"] == "verified", f"status={evidence['status']!r}"
    assert evidence["blockers"] == [], f"blockers remain: {evidence['blockers']!r}"

    ha_mcp = evidence["ha_mcp"]
    required = {
        "ha_mcp.skill_guide": ha_mcp["skill_guide"],
        "ha_mcp.entity_search": ha_mcp["entity_search"],
        "ha_mcp.automation_crud": ha_mcp["automation_crud"],
        "ha_mcp.traces": ha_mcp["traces"],
        "ha_mcp.labels": ha_mcp["labels"],
        "ha_mcp.in_process_integration": ha_mcp["in_process_integration"]["status"],
        "provider.openai_compatible": evidence["provider"]["openai_compatible"],
        "planner.read_only_tool_filter": evidence["planner"]["read_only_tool_filter"],
        "planner.mcp_read_tool_loop": evidence["planner"]["mcp_read_tool_loop"],
    }
    failed = {name: value for name, value in required.items() if value != "verified"}
    assert not failed, f"required qualifications not verified: {failed}"

    crud = ha_mcp["isolated_admin_crud"]
    for key in (
        "administrator_credential_created",
        "label_assignment_verified",
        "update_with_config_hash_verified",
        "stale_config_hash_rejected",
        "config_hash_changed_after_update",
        "true_condition_helper_action_verified",
        "true_trace_verified",
        "delete_not_found_verified",
        "label_read_verified",
    ):
        assert crud[key] is True, f"isolated_admin_crud.{key} is not true"
    assert crud["false_condition_helper_actions"] == 0
    assert crud["false_trace_script_execution"] == "failed_conditions"
    assert crud["true_trace_script_execution"] == "finished"

    isolated = evidence["isolated_environment"]
    assert isolated["cleanup_verified"] is True
    assert isolated["container_present_after_cleanup"] is False
    assert isolated["temporary_directory_present_after_cleanup"] is False

    safety = evidence["safety"]
    for key in (
        "avr_operated",
        "tivoo_audio_played",
        "household_entity_operated",
        "production_ha_restarted",
        "nas_stress_tested",
        "secrets_recorded_in_evidence",
    ):
        assert safety[key] is False, f"safety.{key} must remain false"


def _check(path: Path) -> int:
    try:
        _assert_verified(_load_evidence(path))
    except (AssertionError, KeyError, json.JSONDecodeError) as err:
        print(f"UNVERIFIED: {err}", file=sys.stderr)
        return 1
    print(f"VERIFIED: {path}")
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--evidence",
        type=Path,
        default=DEFAULT_EVIDENCE,
        help="Qualification evidence JSON path.",
    )
    parser.add_argument(
        "--check-existing",
        action="store_true",
        help="Explicitly validate frozen evidence; this is also the default mode.",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    return _check(args.evidence)


if __name__ == "__main__":
    raise SystemExit(main())
