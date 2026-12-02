"""Task-scoped filesystem for the autonomous workflow Builder."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_DEFAULT_TTL = timedelta(hours=24)
_MAX_FILE_BYTES = 1_048_576


class WorkspaceAccessError(ValueError):
    """A requested path or task identity escaped the Builder workspace policy."""


class WorkspaceManager:
    """Own task workspaces and keep every path inside one task directory."""

    def __init__(
        self,
        root: Path | str,
        *,
        skills_root: Path | str,
        templates_root: Path | str,
        terminal_ttl: timedelta = _DEFAULT_TTL,
        uid_isolation: bool = True,
    ) -> None:
        self.root = Path(root)
        self.skills_root = Path(skills_root)
        self.templates_root = Path(templates_root)
        self.terminal_ttl = terminal_ttl
        self.uid_isolation = uid_isolation and os.geteuid() == 0
        self._owner_lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self._state_root = self.root / ".state"
        self._owner_root = self.root / ".owners"
        self._state_root.mkdir(mode=0o700, exist_ok=True)
        self._owner_root.mkdir(mode=0o700, exist_ok=True)
        if self.uid_isolation:
            os.chmod(self.root, 0o711)
            os.chmod(self._state_root, 0o700)
            os.chmod(self._owner_root, 0o700)

    @staticmethod
    def _validate_task_session_id(task_session_id: str) -> str:
        if not isinstance(task_session_id, str) or not _TASK_ID.fullmatch(
            task_session_id
        ):
            raise WorkspaceAccessError("invalid task_session_id")
        if task_session_id in {".", ".."}:
            raise WorkspaceAccessError("invalid task_session_id")
        return task_session_id

    def _session_dir(self, task_session_id: str, *, create: bool = False) -> Path:
        task_session_id = self._validate_task_session_id(task_session_id)
        path = self.root / task_session_id
        if path.is_symlink():
            raise WorkspaceAccessError("task root cannot be a symlink")
        if create and not path.exists():
            with self._owner_lock:
                if not path.exists():
                    path.mkdir(mode=0o700)
                    if self.uid_isolation:
                        uid = self._session_uid(task_session_id)
                        os.chown(path, uid, uid)
                        os.chmod(path, 0o700)
        return path

    def _mapping_path(self, task_session_id: str) -> Path:
        digest = hashlib.sha256(task_session_id.encode()).hexdigest()
        return self._owner_root / f"{digest}.json"

    def _session_uid(self, task_session_id: str) -> int:
        with self._owner_lock:
            return self._allocate_session_uid(task_session_id)

    def _allocate_session_uid(self, task_session_id: str) -> int:
        mapping = self._mapping_path(task_session_id)
        if mapping.is_file():
            payload = json.loads(mapping.read_text(encoding="utf-8"))
            return int(payload["uid"])
        used = set()
        for path in self._owner_root.glob("*.json"):
            try:
                used.add(int(json.loads(path.read_text(encoding="utf-8"))["uid"]))
            except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                continue
        candidate = (
            20_000
            + int(hashlib.sha256(task_session_id.encode()).hexdigest()[:8], 16) % 30_000
        )
        for _ in range(30_000):
            if candidate not in used:
                break
            candidate = 20_000 + ((candidate - 19_999) % 30_000)
        else:
            raise WorkspaceAccessError("no session uid available")
        mapping.write_text(
            json.dumps({"task_session_id": task_session_id, "uid": candidate}),
            encoding="utf-8",
        )
        os.chmod(mapping, 0o600)
        return candidate

    def session_uid(self, task_session_id: str) -> int | None:
        """Return the dedicated execution uid when production isolation is active."""
        self._validate_task_session_id(task_session_id)
        return self._session_uid(task_session_id) if self.uid_isolation else None

    def session_dir(self, task_session_id: str) -> Path:
        path = self._session_dir(task_session_id, create=True)
        return path

    def resolve_path(
        self, task_session_id: str, relative_path: str, *, must_exist: bool = False
    ) -> Path:
        if (
            not isinstance(relative_path, str)
            or not relative_path
            or "\x00" in relative_path
        ):
            raise WorkspaceAccessError("path is required")
        requested = Path(relative_path)
        if requested.is_absolute():
            raise WorkspaceAccessError("absolute path is forbidden")
        base = self._session_dir(task_session_id, create=True).resolve(strict=True)
        try:
            resolved = (base / requested).resolve(strict=must_exist)
        except FileNotFoundError as exc:
            raise WorkspaceAccessError("path does not exist") from exc
        if resolved != base and base not in resolved.parents:
            raise WorkspaceAccessError("path escapes task workspace")
        return resolved

    @contextmanager
    def _directory_fd(self, task: str, parts: tuple[str, ...], *, create: bool = False):
        """Pin each directory; never resolve and later reopen a mutable path."""
        fd = os.open(
            self.session_dir(task), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        try:
            for part in parts:
                if part in {"", ".", ".."}:
                    raise WorkspaceAccessError("invalid path component")
                created = False
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                        created = True
                    except FileExistsError:
                        pass
                child = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
                os.close(fd)
                fd = child
                if self.uid_isolation:
                    uid = self._session_uid(task)
                    if created:
                        os.fchown(fd, uid, uid)
                    elif os.fstat(fd).st_uid != uid:
                        raise WorkspaceAccessError("directory is not owned by task")
            yield fd
        except OSError as exc:
            raise WorkspaceAccessError("unsafe or missing workspace directory") from exc
        finally:
            os.close(fd)

    @staticmethod
    def _file_parts(relative_path: str) -> tuple[str, ...]:
        if (
            not isinstance(relative_path, str)
            or not relative_path
            or "\x00" in relative_path
        ):
            raise WorkspaceAccessError("path is required")
        path = Path(relative_path)
        if path.is_absolute() or not path.parts or ".." in path.parts:
            raise WorkspaceAccessError("path escapes task workspace")
        return path.parts

    def materialize(self, task_session_id: str, refs: Mapping[str, str]) -> Path:
        base = self._session_dir(task_session_id, create=True)
        for directory in ("plan", "src", "tests", "artifacts", "logs"):
            with self._directory_fd(task_session_id, (directory,), create=True):
                pass
        for relative_path, content in refs.items():
            self.write_text(task_session_id, relative_path, content)
        self._state_path(task_session_id).unlink(missing_ok=True)
        return base

    def read_text(self, task_session_id: str, relative_path: str) -> str:
        parts = self._file_parts(relative_path)
        with self._directory_fd(task_session_id, parts[:-1]) as parent:
            try:
                fd = os.open(
                    parts[-1],
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=parent,
                )
            except OSError as exc:
                raise WorkspaceAccessError("unsafe or missing workspace file") from exc
            with os.fdopen(fd, "rb") as stream:
                self._check_file(task_session_id, os.fstat(fd))
                content = stream.read(_MAX_FILE_BYTES + 1)
        if len(content) > _MAX_FILE_BYTES:
            raise WorkspaceAccessError("file exceeds read limit")
        return content.decode("utf-8")

    def write_text(
        self, task_session_id: str, relative_path: str, content: str
    ) -> None:
        if not isinstance(content, str) or len(content.encode()) > _MAX_FILE_BYTES:
            raise WorkspaceAccessError("content exceeds write limit")
        parts = self._file_parts(relative_path)
        with self._directory_fd(task_session_id, parts[:-1], create=True) as parent:
            temporary = f".builder-{secrets.token_hex(16)}"
            try:
                # Inspect the old entry without following it or opening devices.
                try:
                    old = os.open(parts[-1], os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
                except FileNotFoundError:
                    pass
                else:
                    try:
                        self._check_file(task_session_id, os.fstat(old))
                    finally:
                        os.close(old)
                fd = os.open(
                    temporary,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=parent,
                )
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(content)
                    stream.flush()
                    if self.uid_isolation:
                        uid = self._session_uid(task_session_id)
                        os.fchown(fd, uid, uid)
                # Never truncate a task-controlled inode: another link may have
                # appeared after inspection. Replace only this directory entry.
                os.replace(temporary, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
            except OSError as exc:
                raise WorkspaceAccessError("unsafe workspace file") from exc
            finally:
                try:
                    os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError:
                    pass

    def _check_file(self, task: str, metadata: os.stat_result) -> None:
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise WorkspaceAccessError("file must be regular and not hardlinked")
        if self.uid_isolation and metadata.st_uid != self._session_uid(task):
            raise WorkspaceAccessError("file is not owned by task")

    def patch_text(
        self, task_session_id: str, relative_path: str, old: str, new: str
    ) -> None:
        if not old:
            raise WorkspaceAccessError("patch old value cannot be empty")
        content = self.read_text(task_session_id, relative_path)
        if content.count(old) != 1:
            raise WorkspaceAccessError("patch target must occur exactly once")
        self.write_text(task_session_id, relative_path, content.replace(old, new, 1))

    def _state_path(self, task_session_id: str) -> Path:
        digest = hashlib.sha256(
            self._validate_task_session_id(task_session_id).encode()
        ).hexdigest()
        return self._state_root / f"{digest}.json"

    def mark_terminal(
        self, task_session_id: str, status: str, *, now: datetime | None = None
    ) -> None:
        self._session_dir(task_session_id, create=True)
        if status not in {"committed", "discarded", "failed"}:
            raise WorkspaceAccessError("invalid terminal status")
        when = now or datetime.now(UTC)
        self._state_path(task_session_id).write_text(
            json.dumps(
                {
                    "task_session_id": task_session_id,
                    "status": status,
                    "terminal_at": when.astimezone(UTC).isoformat(),
                }
            ),
            encoding="utf-8",
        )

    def cleanup_expired(self, *, now: datetime | None = None) -> tuple[str, ...]:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        removed: list[str] = []
        for state_path in sorted(self._state_root.glob("*.json")):
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                task_session_id = self._validate_task_session_id(
                    str(state["task_session_id"])
                )
                terminal_at = datetime.fromisoformat(str(state["terminal_at"]))
                if terminal_at.tzinfo is None:
                    terminal_at = terminal_at.replace(tzinfo=UTC)
            except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                continue
            if current - terminal_at.astimezone(UTC) <= self.terminal_ttl:
                continue
            shutil.rmtree(self._session_dir(task_session_id), ignore_errors=True)
            state_path.unlink(missing_ok=True)
            # Retain UID tombstones: an escaped old process must never acquire
            # the identity of a different future task after workspace expiry.
            removed.append(task_session_id)
        return tuple(removed)
