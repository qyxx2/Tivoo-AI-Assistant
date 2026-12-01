"""Append-only workflow facts, executor-backed IO and bounded history views.

Only the Runner supplies execution facts. This store does not execute, verify
postconditions or infer playback completion. Runtime assembly belongs to B7.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Iterator, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from heapq import nlargest
from itertools import islice
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)
_TERMINALS = frozenset(
    {
        "verified_success",
        "accepted_unverified",
        "partial",
        "failed",
        "cancelled",
        "interrupted",
    }
)
_FIELDS = {
    "run_started": {
        "workflow_name_snapshot",
        "trigger",
        "request_id",
        "operation",
        "payload_hash",
        "definition_hash",
        "started_at",
        "source_turn_id",
        "task_session_id",
        "endpoint_id",
    },
    "step_completed": {
        "step_type",
        "started_at",
        "finished_at",
        "status",
        "result_summary",
        "output_values",
        "verification",
    },
    "step_failed": {
        "step_type",
        "started_at",
        "finished_at",
        "error",
        "partial_output",
    },
    "run_terminal": {
        "status",
        "result_summary",
        "output_values",
        "error",
        "finished_at",
    },
    "trigger_missed": {"workflow_name_snapshot", "trigger", "scheduled_at", "reason"},
    "announcement_linked": {"voice_event_id", "requested_policy"},
}
_REQUIRED = {
    "run_started": {
        "workflow_name_snapshot",
        "trigger",
        "definition_hash",
        "started_at",
    },
    "step_completed": {"step_type", "started_at", "finished_at", "status"},
    "step_failed": {"step_type", "started_at", "finished_at", "error"},
    "run_terminal": {"status", "finished_at"},
    "trigger_missed": {"scheduled_at", "reason"},
    "announcement_linked": {"voice_event_id", "requested_policy"},
}
_SENSITIVE = re.compile(
    r"authorization|token|password|passwd|secret|apikey|cookie|headers?|rawbody|rawresponse|workflow(snapshot|definition)",
    re.IGNORECASE,
)
_AUTH_TEXT = re.compile(
    r"(?:authorization\s*[:=]\s*)?(?:bearer|basic)\s+[^\s,;\"']+", re.IGNORECASE
)
_SECRET_TEXT = re.compile(
    r"\b(?:authorization|[\w-]*(?:token|password|secret|api[_-]?key)[\w-]*)\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.IGNORECASE,
)
_URL_AUTH = re.compile(r"(https?://)[^\s/@]+:[^\s/@]+@", re.IGNORECASE)
_MAX_LINE = 32 * 1024
_MAX_PAYLOAD = 16 * 1024
_MAX_TOTAL = 64 * 1024 * 1024


def _time(value: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError("Timestamp must be an ISO string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Timestamp must have timezone")
    return parsed


def _text(value: str) -> str:
    # Raw credential/header assignments (including embedded JSON) are not a
    # display summary. Drop the full text, including nonstandard header values.
    if re.search(
        r"\b(?:authorization|headers?|[\w-]*(?:token|password|secret|api[_-]?key)[\w-]*)[\"']?\s*[:=]",
        value,
        re.IGNORECASE,
    ):
        return "[redacted]"
    # Redact before truncating so a truncated bearer prefix cannot escape.
    return _URL_AUTH.sub(
        r"\1[redacted]@",
        _SECRET_TEXT.sub("[redacted]", _AUTH_TEXT.sub("[redacted]", value)),
    )[:1024]


def _safe(value: Any, depth: int = 0, budget: list[int] | None = None) -> Any:
    # Bound work while walking, including shared/cyclic container graphs. A
    # post-serialization size check alone cannot prevent exponential expansion.
    if budget is None:
        budget = [256, 8192]
    if depth >= 8 or budget[0] <= 0 or budget[1] <= 0:
        return "[truncated]"
    budget[0] -= 1
    if isinstance(value, Mapping):
        result = {}
        for key, item in islice(value.items(), 64):
            if budget[0] <= 0 or budget[1] <= 0:
                result["_truncated"] = True
                break
            if not isinstance(key, str) or _SENSITIVE.search(
                re.sub(r"[^a-z0-9]", "", key[:1024].lower())
            ):
                continue
            key = _text(key[:4096])
            budget[1] -= len(key.encode())
            result[key] = _safe(item, depth + 1, budget)
        return result
    if isinstance(value, (tuple, list)):
        result = []
        for item in islice(value, 64):
            if budget[0] <= 0 or budget[1] <= 0:
                result.append("[truncated]")
                break
            result.append(_safe(item, depth + 1, budget))
        return result
    if isinstance(value, str):
        # Only inspect a bounded prefix. If credentials cross that boundary,
        # the assignment/auth prefix redacts the entire remaining prefix.
        result = (
            _text(value[:4096])
            .encode()[: max(0, budget[1])]
            .decode("utf-8", errors="ignore")
        )
        budget[1] -= len(result.encode())
        return result
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int) and value.bit_length() <= 4096:
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return "[unsupported]"


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


@dataclass(frozen=True)
class RunJournalEventV1:
    """V1 public event envelope; payload is validated and cropped at the boundary."""

    event_id: str
    event_type: str
    occurred_at: str
    run_id: str | None
    workflow_id: str | None
    workflow_revision: int | None
    payload: Mapping[str, Any] = field(default_factory=dict)
    ephemeral_definition_id: str | None = None
    parent_run_id: str | None = None
    step_id: str | None = None
    schema_version: int = 1

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunJournalEventV1:
        return _validated(cls(**data))


def _validated(event: RunJournalEventV1) -> RunJournalEventV1:
    if event.schema_version != 1 or event.event_type not in _FIELDS:
        raise ValueError("Invalid journal event schema/type")
    for value in (
        event.event_id,
        event.run_id,
        event.workflow_id,
        event.ephemeral_definition_id,
        event.parent_run_id,
        event.step_id,
    ):
        if value is not None and (
            not isinstance(value, str)
            or not value
            or len(value) > 128
            or _text(value) != value
        ):
            raise ValueError("Invalid journal identity")
    if event.event_id is None or (event.run_id is None) != (
        event.event_type == "trigger_missed"
    ):
        raise ValueError("Missing event/run identity")
    if event.workflow_id is None:
        if (
            not event.ephemeral_definition_id
            or event.workflow_revision is not None
            or event.event_type == "trigger_missed"
        ):
            raise ValueError("Ephemeral identity is required")
    elif type(event.workflow_revision) is not int or event.workflow_revision < 1:
        raise ValueError("Workflow revision is required")
    if event.event_type.startswith("step_") and not event.step_id:
        raise ValueError("Step identity is required")
    _time(event.occurred_at)
    if (
        not isinstance(event.payload, Mapping)
        or not _REQUIRED[event.event_type] <= event.payload.keys()
    ):
        raise ValueError("Missing event payload fields")
    payload = {
        key: _safe(event.payload[key])
        for key in _FIELDS[event.event_type]
        if key in event.payload
    }
    for key in ("started_at", "finished_at", "scheduled_at"):
        if key in payload:
            _time(payload[key])
    if event.event_type == "run_terminal" and payload["status"] not in _TERMINALS:
        raise ValueError("Invalid run terminal")
    if event.event_type == "run_started" and (
        not isinstance(payload["workflow_name_snapshot"], str)
        or not isinstance(payload["definition_hash"], str)
    ):
        raise ValueError("Invalid run start")
    if "trigger" in payload:
        trigger = payload["trigger"]
        if not isinstance(trigger, dict) or any(
            key in trigger
            and trigger[key] is not None
            and not isinstance(trigger[key], str)
            for key in ("type", "source", "scheduled_at")
        ):
            raise ValueError("Invalid trigger snapshot")
        if trigger.get("scheduled_at") is not None:
            _time(trigger["scheduled_at"])
    if event.event_type == "trigger_missed" and payload["reason"] not in {
        "busy",
        "restart_window_expired",
    }:
        raise ValueError("Invalid missed reason")
    # Drop large optional structured values whole, explicitly marking cropping.
    # Required lifecycle fields are always preserved.
    for key in (
        "output_values",
        "partial_output",
        "verification",
        "error",
        "result_summary",
    ):
        if len(_encode(payload).encode()) <= _MAX_PAYLOAD:
            break
        if key in payload:
            payload[key] = (
                {"truncated": True} if key != "result_summary" else "[truncated]"
            )
    if len(_encode(payload).encode()) > _MAX_PAYLOAD:
        raise ValueError("Journal payload exceeds bound")
    return replace(event, payload=payload)


@dataclass(frozen=True)
class RunSummaryV1:
    run_id: str | None
    workflow_id: str | None
    workflow_revision: int | None
    workflow_name_snapshot: str | None
    parent_run_id: str | None
    trigger_type: str | None
    trigger_source: str | None
    scheduled_at: str | None
    started_at: str | None
    finished_at: str | None = None
    status: str = "running"
    duration_ms: int | None = None
    step_count: int = 0
    completed_count: int = 0
    result_summary: Any = None
    output_values: Any = None
    error: Any = None
    announcement_status: str | None = None
    voice_event_id: str | None = None
    ephemeral_definition_id: str | None = None
    event_id: str = ""


def _summary(event: RunJournalEventV1) -> RunSummaryV1:
    payload = event.payload
    trigger = payload.get("trigger", {})
    return RunSummaryV1(
        run_id=event.run_id,
        workflow_id=event.workflow_id,
        workflow_revision=event.workflow_revision,
        workflow_name_snapshot=payload.get("workflow_name_snapshot"),
        parent_run_id=event.parent_run_id,
        trigger_type=trigger.get("type"),
        trigger_source=trigger.get("source"),
        scheduled_at=payload.get("scheduled_at", trigger.get("scheduled_at")),
        started_at=payload.get("started_at"),
        status="missed" if event.event_type == "trigger_missed" else "running",
        ephemeral_definition_id=event.ephemeral_definition_id,
        event_id=event.event_id,
    )


def _same_run(summary: RunSummaryV1, event: RunJournalEventV1) -> bool:
    return (
        summary.run_id,
        summary.workflow_id,
        summary.workflow_revision,
        summary.ephemeral_definition_id,
        summary.parent_run_id,
    ) == (
        event.run_id,
        event.workflow_id,
        event.workflow_revision,
        event.ephemeral_definition_id,
        event.parent_run_id,
    )


def _apply(summary: RunSummaryV1, event: RunJournalEventV1) -> RunSummaryV1:
    if not _same_run(summary, event):
        _LOGGER.warning("Workflow Run Journal ignored mismatched run fact")
        return summary
    payload = event.payload
    if event.event_type.startswith("step_"):
        return replace(
            summary,
            step_count=summary.step_count + 1,
            completed_count=summary.completed_count
            + (event.event_type == "step_completed"),
        )
    if event.event_type == "run_terminal" and summary.status == "running":
        duration = max(
            0,
            int(
                (
                    _time(payload["finished_at"]) - _time(summary.started_at)
                ).total_seconds()
                * 1000
            ),
        )
        return replace(
            summary,
            status=payload["status"],
            finished_at=payload["finished_at"],
            duration_ms=duration,
            result_summary=payload.get("result_summary"),
            output_values=payload.get("output_values"),
            error=payload.get("error"),
        )
    if event.event_type == "announcement_linked":
        return replace(
            summary,
            voice_event_id=payload["voice_event_id"],
            announcement_status="requested",
        )
    return summary


@dataclass(frozen=True)
class RunDetailV1:
    summary: RunSummaryV1
    events: tuple[RunJournalEventV1, ...]
    truncated: bool = False


def _key(summary: RunSummaryV1) -> tuple[datetime, str]:
    return _time(
        summary.started_at or summary.scheduled_at
    ), summary.run_id or summary.event_id


class RunJournal:
    """One global store; all disk operations run off the HA event loop.

    Recent memory holds at most 500 summaries, never step facts. Queries scan
    retained files in bounded batches, so older history is still pageable.
    ``before`` is a run_id (event_id for missed triggers), with stable time/ID
    ordering. Unknown cursors fail explicitly. Audit degradation is sticky for
    this lifetime; reads never pass an incomplete history off as healthy.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self.directory = Path(hass.config.path("tivoo", "control-center", "workflows"))
        self._timezone = ZoneInfo(hass.config.time_zone)
        self._lock = asyncio.Lock()
        self._last_cleanup: date | None = None
        self._recent: tuple[RunSummaryV1, ...] = ()
        self.audit_health = "healthy"

    @property
    def recent(self) -> tuple[RunSummaryV1, ...]:
        return deepcopy(self._recent)

    def _degraded(self, operation: str) -> None:
        self.audit_health = "degraded"
        # Exception text, payloads and raw broken rows may themselves be secrets.
        _LOGGER.warning("Workflow Run Journal audit_degraded: %s", operation)

    def _day(self, now: datetime) -> date:
        return now.astimezone(self._timezone).date()

    def _paths(self) -> list[Path]:
        today = self._day(dt_util.utcnow())
        result = []
        for path in sorted(self.directory.glob("runs-????-??-??.jsonl")):
            try:
                day = date.fromisoformat(path.stem[5:])
            except ValueError:
                continue
            if today - timedelta(days=29) <= day <= today:
                result.append(path)
        return result

    def _events(self) -> Iterator[RunJournalEventV1]:
        for path in self._paths():
            try:
                with path.open("rb") as stream:
                    while line := stream.readline(_MAX_LINE + 1):
                        if len(line) > _MAX_LINE:
                            while not line.endswith(b"\n"):
                                line = stream.readline(_MAX_LINE + 1)
                                if not line:
                                    break
                            self._degraded("skipped malformed oversized row")
                            continue
                        try:
                            yield RunJournalEventV1.from_dict(json.loads(line))
                        except (
                            ValueError,
                            TypeError,
                            KeyError,
                            AttributeError,
                            OverflowError,
                            RecursionError,
                        ):
                            self._degraded("skipped malformed row")
            except OSError:
                self._degraded("file read failed")

    async def async_start(self) -> None:
        await self.async_cleanup_if_due(dt_util.utcnow())
        async with self._lock:
            try:
                self._recent = tuple(
                    await self._hass.async_add_executor_job(self._query, {}, 500, None)
                )
            except OSError:
                self._degraded("startup read failed")

    def _detail(self, run_id: str) -> RunDetailV1 | None:
        summary = None
        events = []
        size = 0
        truncated = False
        for event in self._events():
            if event.run_id != run_id:
                continue
            if event.event_type == "run_started":
                if summary is not None:
                    continue
                summary = _summary(event)
            elif summary is None:
                continue
            elif event.event_type == "run_terminal" and summary.status != "running":
                _LOGGER.warning("Workflow Run Journal ignored duplicate terminal")
                continue
            else:
                summary = _apply(summary, event)
            size += len(_encode(event.as_dict()).encode())
            if size <= _MAX_LINE:
                events.append(event)
            else:
                truncated = True
        return RunDetailV1(summary, tuple(events), truncated) if summary else None

    async def async_run_detail(self, run_id: str) -> RunDetailV1 | None:
        async with self._lock:
            try:
                return await self._hass.async_add_executor_job(self._detail, run_id)
            except OSError:
                self._degraded("detail read failed")
                return None

    def _batch(
        self, filters: Mapping[str, Any], before: tuple | None
    ) -> list[RunSummaryV1]:
        def starts():
            for event in self._events():
                if event.event_type not in {"run_started", "trigger_missed"}:
                    continue
                summary = _summary(event)
                if before is not None and _key(summary) >= before:
                    continue
                if any(
                    getattr(summary, key) != value
                    for key, value in filters.items()
                    if key != "status"
                ):
                    continue
                yield summary

        selected = nlargest(500, starts(), key=_key)
        by_run = {item.run_id: item for item in selected if item.run_id is not None}
        seen = set()
        for event in self._events():
            if event.run_id not in by_run:
                continue
            if event.event_type == "run_started":
                if event.event_id == by_run[event.run_id].event_id:
                    seen.add(event.run_id)
            elif event.run_id in seen:
                by_run[event.run_id] = _apply(by_run[event.run_id], event)
        return [by_run.get(item.run_id, item) for item in selected]

    def _query(
        self, filters: Mapping[str, Any], limit: int, before: str | None
    ) -> list[RunSummaryV1]:
        cursor = None
        if before is not None:
            for event in self._events():
                if (
                    event.event_type in {"run_started", "trigger_missed"}
                    and (event.run_id or event.event_id) == before
                ):
                    cursor = _key(_summary(event))
                    break
            if cursor is None:
                raise ValueError("Unknown history cursor")
        result = []
        while batch := self._batch(filters, cursor):
            result.extend(
                item
                for item in batch
                if "status" not in filters or item.status == filters["status"]
            )
            if len(result) >= limit or len(batch) < 500:
                break
            cursor = _key(batch[-1])
        return result[:limit]

    async def async_recent_runs(
        self,
        filters: Mapping[str, Any] | None = None,
        limit: int = 50,
        before: str | None = None,
    ) -> list[RunSummaryV1]:
        filters = dict(filters or {})
        if set(filters) - {
            "workflow_id",
            "status",
            "parent_run_id",
            "ephemeral_definition_id",
        }:
            raise ValueError("Unsupported run filter")
        if type(limit) is not int or limit < 1:
            raise ValueError("Invalid page limit")
        async with self._lock:
            try:
                return await self._hass.async_add_executor_job(
                    self._query, filters, min(limit, 100), before
                )
            except OSError:
                self._degraded("query read failed")
                return []

    def _append(self, event: RunJournalEventV1) -> bool:
        if event.run_id is not None:
            detail = self._detail(event.run_id)
            if event.event_type == "run_started" and detail:
                return False
            if detail and not _same_run(detail.summary, event):
                raise ValueError("Run identity/revision mismatch")
            if (
                detail
                and event.event_type == "run_terminal"
                and detail.summary.status != "running"
            ):
                _LOGGER.warning("Workflow Run Journal ignored duplicate terminal")
                return False
        encoded = _encode(event.as_dict()).encode()
        if len(encoded) + 1 > _MAX_LINE:
            raise ValueError("Journal event exceeds bound")
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"runs-{self._day(dt_util.utcnow()).isoformat()}.jsonl"
        with path.open("a+b") as stream:
            # A crash may leave a non-newline-terminated tail. Isolate it rather
            # than concatenating a new valid event onto a malformed old row.
            stream.seek(0, 2)
            if stream.tell():
                stream.seek(-1, 2)
                if stream.read(1) != b"\n":
                    stream.write(b"\n")
            stream.write(encoded + b"\n")
            stream.flush()
        return True

    async def async_append(self, event: RunJournalEventV1) -> None:
        event = _validated(event)
        task = asyncio.create_task(self._async_append_serialized(event))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def _async_append_serialized(self, event: RunJournalEventV1) -> None:
        await self.async_cleanup_if_due(dt_util.utcnow())
        async with self._lock:
            try:
                written = await self._hass.async_add_executor_job(self._append, event)
            except OSError:
                self._degraded("append failed")
                return
            if written:
                rows = list(self._recent)
                if event.event_type in {"run_started", "trigger_missed"}:
                    rows.append(_summary(event))
                else:
                    rows = [
                        _apply(row, event) if row.run_id == event.run_id else row
                        for row in rows
                    ]
                self._recent = tuple(nlargest(500, rows, key=_key))

    async def async_recover_interrupted(self, now: datetime) -> list[str]:
        recovered = []
        before = None
        while True:
            rows = await self.async_recent_runs(
                filters={"status": "running"}, limit=100, before=before
            )
            if not rows:
                break
            for row in rows:
                await self.async_append(
                    RunJournalEventV1(
                        event_id=uuid4().hex,
                        event_type="run_terminal",
                        occurred_at=now.isoformat(),
                        run_id=row.run_id,
                        workflow_id=row.workflow_id,
                        workflow_revision=row.workflow_revision,
                        ephemeral_definition_id=row.ephemeral_definition_id,
                        parent_run_id=row.parent_run_id,
                        payload={
                            "status": "interrupted",
                            "finished_at": now.isoformat(),
                            "error": {"reason": "ha_restart"},
                        },
                    )
                )
                detail = await self.async_run_detail(row.run_id)
                if detail and detail.summary.status == "interrupted":
                    recovered.append(row.run_id)
            before = rows[-1].run_id
        return recovered

    def _cleanup(self, today: date) -> bool:
        changed = False
        paths = []
        for path in self.directory.glob("runs-????-??-??.jsonl"):
            try:
                day = date.fromisoformat(path.stem[5:])
            except ValueError:
                continue
            if day < today - timedelta(days=29):
                path.unlink()
                changed = True
            else:
                paths.append((day, path, path.stat().st_size))
        total = sum(size for _, _, size in paths)
        for day, path, size in sorted(paths):
            if total <= _MAX_TOTAL:
                break
            if day < today:
                path.unlink()
                changed = True
                total -= size
        return changed

    async def async_cleanup_if_due(self, now: datetime) -> None:
        async with self._lock:
            today = self._day(now)
            if self._last_cleanup == today:
                return
            self._last_cleanup = today
            try:
                changed = await self._hass.async_add_executor_job(self._cleanup, today)
                if changed:
                    self._recent = tuple(
                        await self._hass.async_add_executor_job(
                            self._query, {}, 500, None
                        )
                    )
            except OSError:
                self._degraded("retention cleanup failed")
