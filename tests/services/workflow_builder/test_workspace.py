from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from workflow_builder.workspace import WorkspaceAccessError, WorkspaceManager


def manager(tmp_path: Path) -> WorkspaceManager:
    skills = tmp_path / "skills"
    templates = tmp_path / "templates"
    skills.mkdir()
    templates.mkdir()
    return WorkspaceManager(
        tmp_path / "workspace",
        skills_root=skills,
        templates_root=templates,
        uid_isolation=False,
    )


def test_workspace_operations_are_confined_to_one_task_and_reject_symlink_escape(
    tmp_path: Path,
) -> None:
    workspaces = manager(tmp_path)
    workspaces.materialize("task-a", {"current-draft.json": '{"revision":1}'})
    workspaces.materialize("task-b", {"secret.txt": "other task"})

    workspaces.write_text("task-a", "src/main.py", "print('v1')\n")
    assert workspaces.read_text("task-a", "src/main.py") == "print('v1')\n"
    workspaces.patch_text("task-a", "src/main.py", "v1", "v2")
    assert workspaces.read_text("task-a", "src/main.py") == "print('v2')\n"

    with pytest.raises(WorkspaceAccessError):
        workspaces.read_text("task-a", "../task-b/secret.txt")
    with pytest.raises(WorkspaceAccessError):
        workspaces.read_text("../task-b", "secret.txt")
    with pytest.raises(WorkspaceAccessError):
        workspaces.write_text("task-a", "/tmp/outside", "no")

    (tmp_path / "workspace" / "task-a" / "escape").symlink_to(
        tmp_path / "workspace" / "task-b", target_is_directory=True
    )
    with pytest.raises(WorkspaceAccessError):
        workspaces.read_text("task-a", "escape/secret.txt")


def test_terminal_workspace_ttl_is_24h_and_missing_workspace_rebuilds_from_refs(
    tmp_path: Path,
) -> None:
    workspaces = manager(tmp_path)
    started = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    refs = {
        "request.json": '{"text":"test"}',
        "current-draft.json": '{"draft_id":"d1"}',
    }
    workspaces.materialize("task-a", refs)
    workspaces.mark_terminal("task-a", "committed", now=started)

    assert (
        workspaces.cleanup_expired(now=started + timedelta(hours=23, minutes=59)) == ()
    )
    assert (tmp_path / "workspace" / "task-a").is_dir()

    assert workspaces.cleanup_expired(now=started + timedelta(hours=24, seconds=1)) == (
        "task-a",
    )
    assert not (tmp_path / "workspace" / "task-a").exists()

    workspaces.materialize("task-a", refs)
    assert (
        workspaces.read_text("task-a", "current-draft.json")
        == refs["current-draft.json"]
    )
    assert workspaces.read_text("task-a", "request.json") == refs["request.json"]
