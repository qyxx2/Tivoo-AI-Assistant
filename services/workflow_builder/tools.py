"""Bounded Builder tools exposed to the trusted Reasoning Tool Broker."""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from .workspace import WorkspaceAccessError, WorkspaceManager


class ToolPolicyError(ValueError):
    """A Builder tool request violates the static service policy."""


class ToolExecutionError(RuntimeError):
    """A bounded Builder subprocess did not complete normally."""


class BuilderTools:
    _STRING: ClassVar[dict[str, Any]] = {"type": "string"}
    _STRING_LIST: ClassVar[dict[str, Any]] = {
        "type": "array",
        "items": {"type": "string"},
        "minItems": 1,
    }
    _EXEC_RESULT: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "returncode": {"type": "integer"},
            "stdout": {"type": "string"},
            "stderr": {"type": "string"},
            "truncated": {"type": "boolean"},
        },
        "required": ["returncode", "stdout", "stderr", "truncated"],
        "additionalProperties": False,
    }
    TOOL_SPECS: ClassVar[dict[str, dict[str, Any]]] = {
        "workspace_read": {
            "input_schema": {
                "type": "object",
                "properties": {"path": _STRING},
                "required": ["path"],
                "additionalProperties": False,
            },
            "output_schema": {
                "type": "object",
                "properties": {"content": _STRING},
                "required": ["content"],
                "additionalProperties": False,
            },
        },
        "workspace_write": {
            "input_schema": {
                "type": "object",
                "properties": {"path": _STRING, "content": _STRING},
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            "output_schema": {
                "type": "object",
                "properties": {"bytes": {"type": "integer", "minimum": 0}},
                "required": ["bytes"],
                "additionalProperties": False,
            },
        },
        "workspace_patch": {
            "input_schema": {
                "type": "object",
                "properties": {"path": _STRING, "old": _STRING, "new": _STRING},
                "required": ["path", "old", "new"],
                "additionalProperties": False,
            },
            "output_schema": {
                "type": "object",
                "properties": {"patched": {"type": "boolean"}},
                "required": ["patched"],
                "additionalProperties": False,
            },
        },
        "workspace_exec": {
            "input_schema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "enum": ["python_file", "python_compile"],
                    },
                    "path": _STRING,
                    "paths": _STRING_LIST,
                    "args": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["command"],
                "additionalProperties": False,
            },
            "output_schema": _EXEC_RESULT,
        },
        "workspace_test": {
            "input_schema": {
                "type": "object",
                "properties": {"paths": _STRING_LIST},
                "additionalProperties": False,
            },
            "output_schema": _EXEC_RESULT,
        },
        "workspace_git_status": {
            "input_schema": {"type": "object", "additionalProperties": False},
            "output_schema": _EXEC_RESULT,
        },
        "workspace_git_diff": {
            "input_schema": {"type": "object", "additionalProperties": False},
            "output_schema": _EXEC_RESULT,
        },
        "workspace_git_commit": {
            "input_schema": {
                "type": "object",
                "properties": {"message": _STRING},
                "required": ["message"],
                "additionalProperties": False,
            },
            "output_schema": _EXEC_RESULT,
        },
        "skill_list": {
            "input_schema": {"type": "object", "additionalProperties": False},
            "output_schema": {
                "type": "object",
                "properties": {
                    "skills": {"type": "array", "items": {"type": "string"}}
                },
                "required": ["skills"],
                "additionalProperties": False,
            },
        },
        "skill_read": {
            "input_schema": {
                "type": "object",
                "properties": {"skill_ref": _STRING},
                "required": ["skill_ref"],
                "additionalProperties": False,
            },
            "output_schema": {
                "type": "object",
                "properties": {"skill_ref": _STRING, "content": _STRING},
                "required": ["skill_ref", "content"],
                "additionalProperties": False,
            },
        },
    }
    TOOL_NAMES = frozenset(TOOL_SPECS)

    @classmethod
    def tool_specs(cls) -> dict[str, dict[str, Any]]:
        """Return stable Builder schemas independently of qualification status."""
        return {name: dict(spec) for name, spec in cls.TOOL_SPECS.items()}

    def __init__(
        self,
        workspace: WorkspaceManager,
        *,
        timeout_seconds: float = 30.0,
        output_limit: int = 65_536,
    ) -> None:
        self.workspace = workspace
        self.timeout_seconds = timeout_seconds
        self.output_limit = output_limit
        self._execution_lock = threading.RLock()

    def call(
        self, task_session_id: str, tool: str, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        if tool not in self.TOOL_NAMES:
            raise ToolPolicyError("unknown tool")
        if not isinstance(arguments, Mapping):
            raise ToolPolicyError("arguments must be an object")
        try:
            return getattr(self, f"_{tool}")(task_session_id, arguments)
        except WorkspaceAccessError as exc:
            raise ToolPolicyError(str(exc)) from exc

    def _workspace_read(self, task: str, args: Mapping[str, Any]) -> dict[str, Any]:
        return {"content": self.workspace.read_text(task, self._string(args, "path"))}

    def _workspace_write(self, task: str, args: Mapping[str, Any]) -> dict[str, Any]:
        content = self._string(args, "content", allow_empty=True)
        self.workspace.write_text(task, self._string(args, "path"), content)
        return {"bytes": len(content.encode())}

    def _workspace_patch(self, task: str, args: Mapping[str, Any]) -> dict[str, Any]:
        self.workspace.patch_text(
            task,
            self._string(args, "path"),
            self._string(args, "old"),
            self._string(args, "new", allow_empty=True),
        )
        return {"patched": True}

    def _workspace_exec(self, task: str, args: Mapping[str, Any]) -> dict[str, Any]:
        command = self._string(args, "command")
        if command == "python_file":
            path = self.workspace.resolve_path(
                task, self._string(args, "path"), must_exist=True
            )
            if path.suffix != ".py":
                raise ToolPolicyError("python_file requires a .py file")
            extra = args.get("args", [])
            if not isinstance(extra, list) or any(
                not isinstance(v, str) for v in extra
            ):
                raise ToolPolicyError("args must be a string list")
            argv = [sys.executable, str(path), *extra]
        elif command == "python_compile":
            paths = self._relative_paths(task, args.get("paths", ["."]))
            argv = [sys.executable, "-m", "compileall", *paths]
        else:
            raise ToolPolicyError("workspace_exec command is not allowlisted")
        return self._run(task, argv)

    def _workspace_test(self, task: str, args: Mapping[str, Any]) -> dict[str, Any]:
        paths = self._relative_paths(task, args.get("paths", ["tests"]))
        return self._run(task, [sys.executable, "-m", "pytest", "-q", *paths])

    def _workspace_git_status(
        self, task: str, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        self._no_args(args)
        self._ensure_git(task)
        return self._run(task, ["git", "status", "--short"])

    def _workspace_git_diff(self, task: str, args: Mapping[str, Any]) -> dict[str, Any]:
        self._no_args(args)
        self._ensure_git(task)
        return self._run(task, ["git", "diff", "--no-ext-diff"])

    def _workspace_git_commit(
        self, task: str, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        message = self._string(args, "message")
        self._ensure_git(task)
        self._run(task, ["git", "add", "-A"])
        return self._run(task, ["git", "commit", "-m", message])

    def _skill_list(self, task: str, args: Mapping[str, Any]) -> dict[str, Any]:
        del task
        self._no_args(args)
        skills: list[str] = []
        root = self.workspace.skills_root.resolve()
        if root.is_dir():
            for path in sorted(root.glob("*/*/SKILL.md")):
                try:
                    ref = path.parent.relative_to(root).as_posix()
                except ValueError:
                    continue
                skills.append(ref)
        return {"skills": skills}

    def _skill_read(self, task: str, args: Mapping[str, Any]) -> dict[str, Any]:
        del task
        skill_ref = self._string(args, "skill_ref")
        ref_path = Path(skill_ref)
        if ref_path.is_absolute() or ".." in ref_path.parts or len(ref_path.parts) != 2:
            raise ToolPolicyError("invalid skill_ref")
        root = self.workspace.skills_root.resolve()
        path = (root / ref_path / "SKILL.md").resolve(strict=True)
        if root not in path.parents or not path.is_file():
            raise ToolPolicyError("skill_ref escapes skill root")
        return {"skill_ref": skill_ref, "content": path.read_text(encoding="utf-8")}

    def _relative_paths(self, task: str, value: object) -> list[str]:
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(v, str) for v in value)
        ):
            raise ToolPolicyError("paths must be a non-empty string list")
        base = self.workspace.session_dir(task).resolve()
        result = []
        for item in value:
            path = self.workspace.resolve_path(task, item)
            result.append(path.relative_to(base).as_posix() or ".")
        return result

    @staticmethod
    def _string(args: Mapping[str, Any], key: str, *, allow_empty: bool = False) -> str:
        value = args.get(key)
        if not isinstance(value, str) or (not allow_empty and not value):
            raise ToolPolicyError(f"{key} must be a string")
        return value

    @staticmethod
    def _no_args(args: Mapping[str, Any]) -> None:
        if args:
            raise ToolPolicyError("tool does not accept arguments")

    def _ensure_git(self, task: str) -> None:
        base = self.workspace.session_dir(task)
        if (base / ".git").exists():
            return
        self._run(task, ["git", "init", "-q"])
        self._run(task, ["git", "config", "user.email", "builder@tivoo.local"])
        self._run(task, ["git", "config", "user.name", "Tivoo Workflow Builder"])

    def _run(self, task: str, argv: list[str]) -> dict[str, Any]:
        # One process tree at a time on the shared NAS; cleanup owns this UID.
        with self._execution_lock:
            return self._execute(task, argv)

    def _execute(self, task: str, argv: list[str]) -> dict[str, Any]:
        base = self.workspace.session_dir(task)
        uid = self.workspace.session_uid(task)

        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(base),
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        identity: dict[str, Any] = {}
        if uid is not None:
            identity = {"user": uid, "group": uid, "extra_groups": []}
        process = subprocess.Popen(
            argv,
            cwd=base,
            env=env,
            text=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            **identity,
        )
        deadline = time.monotonic() + self.timeout_seconds
        captured = {"stdout": bytearray(), "stderr": bytearray()}
        truncated = False
        try:
            with selectors.DefaultSelector() as selector:
                for name, stream in (
                    ("stdout", process.stdout),
                    ("stderr", process.stderr),
                ):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, self.timeout_seconds)
                    for key, _ in selector.select(remaining):
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        buffer = captured[key.data]
                        available = max(0, self.output_limit - len(buffer))
                        buffer.extend(chunk[:available])
                        truncated |= len(chunk) > available
                process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise ToolExecutionError("workspace command timeout") from exc
        finally:
            try:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if uid is not None:
                    self._kill_session_processes(uid)
            finally:
                # A containment failure must not skip reaping or leave pipe
                # handles open, nor fall back to an unbounded communicate().
                try:
                    if process.poll() is None:
                        process.kill()
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired as exc:
                        raise ToolExecutionError("process cleanup timeout") from exc
                finally:
                    process.stdout.close()
                    process.stderr.close()
        return {
            "returncode": process.returncode,
            "stdout": captured["stdout"].decode("utf-8", "replace"),
            "stderr": captured["stderr"].decode("utf-8", "replace"),
            "truncated": truncated,
        }

    @staticmethod
    def _kill_session_processes(uid: int) -> None:
        """Reap escaped sessions too; dedicated task UIDs are never recycled."""
        # A killed process can no longer fork; repeat to catch children created
        # during the first /proc snapshot. No host processes share this PID ns.
        deadline = time.monotonic() + 1
        while True:
            found = False
            for entry in Path("/proc").iterdir():
                if not entry.name.isdecimal():
                    continue
                try:
                    if entry.stat().st_uid != uid:
                        continue
                    status = (entry / "status").read_text()
                    if "State:\tZ" in status:
                        continue
                    os.kill(int(entry.name), signal.SIGKILL)
                    found = True
                except (FileNotFoundError, ProcessLookupError):
                    continue
            if not found:
                return
            if time.monotonic() >= deadline:
                raise ToolExecutionError("session process cleanup incomplete")
