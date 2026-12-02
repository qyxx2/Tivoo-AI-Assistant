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


def test_materialize_rejects_symlink_in_standard_directory(tmp_path: Path) -> None:
    workspaces = manager(tmp_path)
    victim = workspaces.materialize("victim", {"private.txt": "private"})
    attacker = workspaces.session_dir("attacker")
    (attacker / "src").symlink_to(victim, target_is_directory=True)
    with pytest.raises(WorkspaceAccessError):
        workspaces.materialize("attacker", {})
    assert workspaces.read_text("victim", "private.txt") == "private"


def test_task_root_symlink_is_rejected(tmp_path: Path) -> None:
    workspaces = manager(tmp_path)
    victim = workspaces.materialize("victim", {"private.txt": "private"})
    (workspaces.root / "attacker").symlink_to(victim, target_is_directory=True)
    with pytest.raises(WorkspaceAccessError):
        workspaces.read_text("attacker", "private.txt")


def test_workspace_write_rejects_hardlinked_files(tmp_path: Path) -> None:
    import os

    workspaces = manager(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    os.link(outside, workspaces.session_dir("attacker") / "alias.txt")
    with pytest.raises(WorkspaceAccessError):
        workspaces.write_text("attacker", "alias.txt", "tampered")
    assert outside.read_text() == "private"


def test_workspace_read_rejects_hardlinked_files(tmp_path: Path) -> None:
    import os

    workspaces = manager(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    os.link(outside, workspaces.session_dir("attacker") / "alias.txt")
    with pytest.raises(WorkspaceAccessError):
        workspaces.read_text("attacker", "alias.txt")


def test_write_does_not_modify_inode_linked_after_validation(
    tmp_path: Path, monkeypatch
) -> None:
    import os

    workspaces = manager(tmp_path)
    workspaces.write_text("task", "data.txt", "original")
    target = workspaces.session_dir("task") / "data.txt"
    outside = tmp_path / "outside.txt"
    original_fstat = os.fstat
    original_inode = target.stat().st_ino
    linked = False

    def link_after_stat(fd):
        nonlocal linked
        metadata = original_fstat(fd)
        if metadata.st_ino == original_inode and not linked:
            os.link(target, outside)
            linked = True
        return metadata

    monkeypatch.setattr(os, "fstat", link_after_stat)
    workspaces.write_text("task", "data.txt", "updated")
    assert linked
    assert outside.read_text() == "original"
    assert target.read_text() == "updated"


def test_parent_replacement_cannot_redirect_workspace_write(
    tmp_path: Path, monkeypatch
) -> None:
    import os

    workspaces = manager(tmp_path)
    workspaces.write_text("task", "src/data.txt", "original")
    base = workspaces.session_dir("task")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "data.txt").write_text("private")
    original_open = os.open
    replaced = False

    def swap_parent(path, flags, *args, **kwargs):
        nonlocal replaced
        fd = original_open(path, flags, *args, **kwargs)
        if path == "src" and not replaced:
            (base / "src").rename(base / "saved")
            (base / "src").symlink_to(outside, target_is_directory=True)
            replaced = True
        return fd

    monkeypatch.setattr(os, "open", swap_parent)
    workspaces.write_text("task", "src/data.txt", "updated")
    assert replaced
    assert (outside / "data.txt").read_text() == "private"
    assert (base / "saved/data.txt").read_text() == "updated"
