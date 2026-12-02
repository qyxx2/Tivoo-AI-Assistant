"""Real HTTP boundary tests; generated code must not impersonate the broker."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from workflow_builder.server import create_server
from workflow_builder.tools import BuilderTools
from workflow_builder.workspace import WorkspaceManager

pytestmark = pytest.mark.enable_socket


@pytest.mark.parametrize(
    "path,payload",
    [
        (
            "/v1/call",
            {
                "task_session_id": "victim",
                "tool": "workspace_read",
                "arguments": {"path": "private.txt"},
            },
        ),
        (
            "/v1/call",
            {
                "task_session_id": "victim",
                "tool": "workspace_write",
                "arguments": {"path": "private.txt", "content": "tampered"},
            },
        ),
        (
            "/v1/workspace/materialize",
            {"task_session_id": "victim", "refs": {"private.txt": "tampered"}},
        ),
        ("/v1/workspace/terminal", {"task_session_id": "victim", "status": "failed"}),
        ("/v1/workspace/cleanup", {}),
    ],
)
def test_anonymous_task_cannot_invoke_control_plane(
    tmp_path: Path, path, payload
) -> None:
    workspace = WorkspaceManager(
        tmp_path / "workspace",
        skills_root=tmp_path / "skills",
        templates_root=tmp_path / "templates",
        uid_isolation=False,
    )
    workspace.materialize("victim", {"private.txt": "private"})
    server = create_server("127.0.0.1", 0, workspace, BuilderTools(workspace), {})
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        req = Request(
            f"http://127.0.0.1:{server.server_address[1]}{path}",
            data=json.dumps(payload).encode(),
            method="POST",
        )
        with pytest.raises(HTTPError) as error:
            urlopen(req, timeout=2)
        assert error.value.code == 401
        error.value.close()
        assert workspace.read_text("victim", "private.txt") == "private"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("authorization", ["Bearer wrong", "", "Basic invalid"])
def test_bad_credentials_cannot_materialize(tmp_path: Path, authorization: str) -> None:
    workspace = WorkspaceManager(
        tmp_path / "workspace",
        skills_root=tmp_path / "skills",
        templates_root=tmp_path / "templates",
        uid_isolation=False,
    )
    server = create_server(
        "127.0.0.1",
        0,
        workspace,
        BuilderTools(workspace),
        {},
        control_token="trusted-token",
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        req = Request(
            f"http://127.0.0.1:{server.server_address[1]}/v1/workspace/materialize",
            data=b'{"task_session_id":"new-task","refs":{}}',
            headers={"Authorization": authorization},
            method="POST",
        )
        with pytest.raises(HTTPError) as error:
            urlopen(req, timeout=2)
        assert error.value.code == 401
        error.value.close()
        assert not (workspace.root / "new-task").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("kind", ["directory", "fifo", "symlink", "hardlink"])
def test_control_credential_rejects_non_regular_file(tmp_path: Path, kind: str) -> None:
    from workflow_builder.server import _create_control_token

    directory = tmp_path / "runtime"
    directory.mkdir()
    import os

    path = directory / "control-token"
    outside = tmp_path / "outside"
    outside.write_text("unchanged")
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "symlink":
        path.symlink_to(outside)
    else:
        os.link(outside, path)
    with pytest.raises(RuntimeError, match="unsafe control credential"):
        _create_control_token(directory)
    assert outside.read_text() == "unchanged"


def test_control_credential_is_private_and_rotates(tmp_path: Path) -> None:
    import stat

    from workflow_builder.server import _create_control_token

    directory = tmp_path / "runtime"
    first = _create_control_token(directory)
    second = _create_control_token(directory)
    assert first != second
    assert (directory / "control-token").read_text() == second
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "control-token").stat().st_mode) == 0o600
