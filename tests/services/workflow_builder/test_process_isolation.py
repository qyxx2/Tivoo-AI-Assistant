"""Linux production UID checks; run as root in an isolated user/PID namespace."""

from __future__ import annotations

import os
import signal
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from workflow_builder.tools import BuilderTools, ToolExecutionError
from workflow_builder.workspace import WorkspaceManager

pytestmark = pytest.mark.skipif(
    os.geteuid() != 0, reason="requires isolated root/UID mapping"
)


@pytest.fixture
def isolated_tools(monkeypatch):
    monkeypatch.setattr(sys, "executable", os.path.realpath(sys.executable))
    # /tmp is traversable by task UIDs; pytest's private ancestor directories are not.
    with tempfile.TemporaryDirectory(prefix="b11-uid-") as directory:
        base = Path(directory)
        base.chmod(0o711)
        manager = WorkspaceManager(
            base / "workspace",
            skills_root=base / "skills",
            templates_root=base / "templates",
        )
        yield BuilderTools(manager, timeout_seconds=0.4)


def _alive(pid: int) -> bool:
    try:
        status = Path(f"/proc/{pid}/status").read_text()
    except FileNotFoundError:
        return False
    return "State:\tZ" not in status


@pytest.mark.parametrize("nondumpable", [False, True])
@pytest.mark.parametrize("parent_exits", [False, True])
def test_detached_descendant_is_stopped(isolated_tools, nondumpable, parent_exits):
    tools = isolated_tools
    tools.workspace.materialize("task", {})
    tools.workspace.write_text(
        "task",
        "worker.py",
        f"""
import ctypes, os, time
pid = os.fork()
if pid == 0:
    os.setsid()
    if {nondumpable!r}:
        assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0
    with open("child.pid", "w") as stream:
        stream.write(str(os.getpid()))
    os.close(1)
    os.close(2)
    time.sleep(5)
    with open("late.txt", "w") as stream:
        stream.write("late")
    os._exit(0)
while not os.path.exists("child.pid"):
    time.sleep(0.001)
if not {parent_exits!r}:
    time.sleep(5)
""",
    )
    pid = None
    started = time.monotonic()
    try:
        if parent_exits:
            result = tools.call(
                "task",
                "workspace_exec",
                {"command": "python_file", "path": "worker.py"},
            )
            assert result["returncode"] == 0
        else:
            with pytest.raises(ToolExecutionError, match="timeout"):
                tools.call(
                    "task",
                    "workspace_exec",
                    {"command": "python_file", "path": "worker.py"},
                )
        pid = int(tools.workspace.read_text("task", "child.pid"))
        assert not _alive(pid)
        assert not (tools.workspace.session_dir("task") / "late.txt").exists()
        assert time.monotonic() - started < 2
    finally:
        marker = tools.workspace.session_dir("task") / "child.pid"
        if pid is None and marker.exists():
            pid = int(marker.read_text())
        if pid is not None and _alive(pid):
            os.kill(pid, signal.SIGKILL)


def test_cleanup_error_still_reaps_parent_and_closes_pipes(isolated_tools, monkeypatch):
    import workflow_builder.tools as module

    tools = isolated_tools
    tools.workspace.materialize("task", {"slow.py": "import time\ntime.sleep(5)\n"})
    real_popen = module.subprocess.Popen
    children = []

    def record_process(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        children.append(process)
        return process

    def fail_cleanup(uid):
        raise ToolExecutionError("session process cleanup incomplete")

    monkeypatch.setattr(module.subprocess, "Popen", record_process)
    monkeypatch.setattr(tools, "_kill_session_processes", fail_cleanup)
    try:
        with pytest.raises(ToolExecutionError, match="cleanup incomplete"):
            tools.call(
                "task", "workspace_exec", {"command": "python_file", "path": "slow.py"}
            )
        assert children[0].returncode is not None
        assert children[0].stdout.closed
        assert children[0].stderr.closed
    finally:
        for process in children:
            process.kill()
            process.wait(timeout=2)
            process.stdout.close()
            process.stderr.close()


def test_materialize_does_not_change_linked_directory_owner(isolated_tools):
    from workflow_builder.workspace import WorkspaceAccessError

    workspace = isolated_tools.workspace
    victim = workspace.materialize("victim", {"private.txt": "private"})
    before = victim.stat().st_uid
    attacker = workspace.session_dir("attacker")
    (attacker / "src").symlink_to(victim, target_is_directory=True)
    with pytest.raises(WorkspaceAccessError):
        workspace.materialize("attacker", {})
    assert victim.stat().st_uid == before
    assert workspace.read_text("victim", "private.txt") == "private"


def test_foreign_owned_file_is_neither_read_nor_reowned(isolated_tools):
    from workflow_builder.workspace import WorkspaceAccessError

    workspace = isolated_tools.workspace
    base = workspace.session_dir("task")
    foreign = base / "foreign.txt"
    foreign.write_text("private")
    for operation in (
        lambda: workspace.read_text("task", "foreign.txt"),
        lambda: workspace.write_text("task", "foreign.txt", "changed"),
    ):
        with pytest.raises(WorkspaceAccessError):
            operation()
    assert foreign.stat().st_uid == 0
    assert foreign.read_text() == "private"
