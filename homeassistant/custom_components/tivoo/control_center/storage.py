"""Bounded recent index and executor-backed, seven-local-day JSONL history."""

import asyncio
import json
import logging
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from heapq import nlargest
from pathlib import Path
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .models import ConversationEvent, ToolRecord, TurnSummary

_LOGGER = logging.getLogger(__name__)
_MIN_TIME = datetime.min.replace(tzinfo=UTC)


def _key(record: TurnSummary) -> tuple[datetime, str]:
    return record.started_at or _MIN_TIME, record.turn_id


def _decode(data: dict) -> TurnSummary:
    """Restore typed nested immutable records, rejecting unusable rows."""
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("Unsupported history schema")
    data = dict(data)
    if data["started_at"] is not None:
        data["started_at"] = datetime.fromisoformat(data["started_at"])
    if not isinstance(data["turn_id"], str) or not data["turn_id"]:
        raise ValueError("Missing turn identity")
    if data["route"] not in {"local", "qwen", "unresolved"} or data["status"] not in {
        "success",
        "failed",
        "cancelled",
        "interrupted",
    }:
        raise ValueError("Invalid route/status")
    if not isinstance(data["user_text"], str) or (
        data["assistant_text"] is not None
        and not isinstance(data["assistant_text"], str)
    ):
        raise ValueError("Invalid history text")
    data["events"] = tuple(ConversationEvent(**item) for item in data["events"])
    data["tools"] = tuple(ToolRecord(**item) for item in data["tools"])
    # Dataclasses do not enforce annotations. Reject malformed nested fields
    # before they can break filtering/search for every valid row in a page.
    for event in data["events"]:
        if not isinstance(event.text, str) or event.source not in (
            "sherpa",
            "local",
            "qwen",
            "ha",
            "s3",
        ):
            raise ValueError("Invalid history event")
    for tool in data["tools"]:
        if not all(
            isinstance(value, str)
            for value in (tool.tool_call_id, tool.internal_name, tool.display_text)
        ) or tool.source not in ("local", "qwen"):
            raise ValueError("Invalid history tool")
    return TurnSummary(**data)


class TurnHistoryStore:
    """Serialize IO per store; never hold more than 200 recent records.

    Queries stream retained files on demand, keeping only the requested page.
    `before` is the previous page's last turn_id; ties sort by turn_id descending.
    Missing speech_start records sort last and use their file day for retention.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._directory = Path(hass.config.path("tivoo", "control-center"))
        self._timezone = ZoneInfo(hass.config.time_zone)
        self._lock = asyncio.Lock()
        self._recent: tuple[TurnSummary, ...] = ()
        self._recent_days: dict[str, date] = {}
        self._last_cleanup: date | None = None

    def _day(self, now: datetime) -> date:
        return now.astimezone(self._timezone).date()

    def _retained(self, day: date, today: date) -> bool:
        return today - timedelta(days=6) <= day <= today

    def recent(self, limit: int = 200) -> Sequence[TurnSummary]:
        """Read the bounded memory index without IO, excluding expired entries."""
        today = self._day(dt_util.utcnow())
        return tuple(
            item
            for item in self._recent
            if self._retained(self._recent_days[item.turn_id], today)
        )[: max(0, min(limit, 200))]

    async def async_start(self) -> None:
        await self.async_cleanup_if_due(dt_util.utcnow())
        async with self._lock:
            try:
                rows = await self._hass.async_add_executor_job(
                    self._load_recent, self._day(dt_util.utcnow())
                )
                self._recent = tuple(row for row, _ in rows)
                self._recent_days = {row.turn_id: day for row, day in rows}
            except Exception:
                _LOGGER.warning(
                    "Control Center history startup read failed", exc_info=True
                )

    def _rows(self, today: date) -> Iterator[tuple[TurnSummary, date]]:
        for offset in range(7):
            day = today - timedelta(days=offset)
            path = self._directory / f"turns-{day.isoformat()}.jsonl"
            try:
                # Decode each physical row independently: a torn UTF-8 tail
                # must not poison earlier rows in the text decoder buffer.
                with path.open("rb") as stream:
                    for line in stream:
                        try:
                            row = _decode(json.loads(line))
                            if row.started_at is None or self._retained(
                                self._day(row.started_at), today
                            ):
                                yield row, day
                        except (ValueError, TypeError, KeyError, AttributeError):
                            _LOGGER.warning(
                                "Control Center history skipped malformed JSONL row in %s",
                                path.name,
                            )
            except FileNotFoundError:
                continue
            except (OSError, UnicodeError):
                _LOGGER.warning(
                    "Control Center history file read failed: %s",
                    path.name,
                    exc_info=True,
                )

    def _load_recent(self, today: date) -> list[tuple[TurnSummary, date]]:
        return nlargest(200, self._rows(today), key=lambda item: _key(item[0]))

    async def async_append(self, summary: TurnSummary) -> None:
        """One ordinary append per frozen turn; failures preserve the memory view."""
        now = dt_util.utcnow()
        await self.async_cleanup_if_due(now)
        async with self._lock:
            day = self._day(summary.started_at or now)
            # Duplicate publication within the bounded index is harmless.
            if summary.turn_id in self._recent_days:
                return
            rows = [(item, self._recent_days[item.turn_id]) for item in self.recent()]
            if self._retained(day, self._day(now)):
                rows.append((summary, day))
            rows = nlargest(200, rows, key=lambda item: _key(item[0]))
            self._recent = tuple(item for item, _ in rows)
            self._recent_days = {item.turn_id: item_day for item, item_day in rows}
            try:
                await self._hass.async_add_executor_job(self._append, summary, day)
            except Exception:
                _LOGGER.warning("Control Center history append failed", exc_info=True)

    def _append(self, summary: TurnSummary, day: date) -> None:
        line = json.dumps(
            summary.to_dict(),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._directory / f"turns-{day.isoformat()}.jsonl"
        # Separate an interrupted trailing write so subsequent valid rows survive.
        with path.open("a+b") as stream:
            stream.seek(0, 2)
            separator = b""
            if stream.tell():
                stream.seek(-1, 2)
                if stream.read(1) != b"\n":
                    separator = b"\n"
            stream.write(separator + line.encode("utf-8") + b"\n")

    async def async_query(
        self,
        *,
        limit: int = 50,
        before: str | None = None,
        route: str | None = None,
        result: str | None = None,
        source: str | None = None,
        since: datetime | None = None,
        search: str | None = None,
        kind: str | None = None,
    ) -> list[TurnSummary]:
        limit = max(0, min(limit, 100))
        if limit == 0:
            return []
        async with self._lock:
            try:
                return await self._hass.async_add_executor_job(
                    self._query,
                    self._day(dt_util.utcnow()),
                    tuple(self.recent()),
                    limit,
                    before,
                    route,
                    result,
                    source,
                    since,
                    search,
                    kind,
                )
            except Exception:
                _LOGGER.warning("Control Center history query failed", exc_info=True)
                return []

    def _query(
        self, today, recent, limit, before, route, result, source, since, search, kind
    ):
        memory_ids = {row.turn_id for row in recent}

        def records():
            yield from recent
            for row, _ in self._rows(today):
                if row.turn_id not in memory_ids:
                    yield row

        cursor = None
        if before is not None:
            cursor = next(
                (_key(row) for row in records() if row.turn_id == before), None
            )
            if cursor is None:
                return []
        needle = search.casefold() if search else None

        def matches(row):
            if kind == "conversation" and row.started_at is None:
                return False
            if kind == "tool" and not row.tools:
                return False
            if kind == "error" and row.status == "success":
                return False
            if cursor is not None and _key(row) >= cursor:
                return False
            if route is not None and row.route != route:
                return False
            if result is not None:
                statuses = (
                    {"failed", "cancelled", "interrupted"}
                    if result == "failed"
                    else {result}
                )
                if row.status not in statuses:
                    return False
            if source is not None and source not in (
                {row.route}
                | {event.source for event in row.events}
                | {tool.source for tool in row.tools}
            ):
                return False
            if since is not None and (row.started_at is None or row.started_at < since):
                return False
            return needle is None or any(
                needle in text.casefold()
                for text in (
                    row.user_text,
                    row.assistant_text or "",
                    *(tool.display_text for tool in row.tools),
                )
            )

        return nlargest(limit, (row for row in records() if matches(row)), key=_key)

    async def async_get(self, turn_id: str) -> TurnSummary | None:
        """Read a retained turn, including one outside the bounded memory index."""
        async with self._lock:
            for row in self.recent():
                if row.turn_id == turn_id:
                    return row
            today = self._day(dt_util.utcnow())
            try:
                return await self._hass.async_add_executor_job(
                    self._get, turn_id, today
                )
            except Exception:
                _LOGGER.warning("Control Center history detail failed", exc_info=True)
                return None

    def _get(self, turn_id: str, today: date) -> TurnSummary | None:
        return next(
            (row for row, _ in self._rows(today) if row.turn_id == turn_id), None
        )

    async def async_cleanup_if_due(self, now: datetime) -> None:
        async with self._lock:
            today = self._day(now)
            if self._last_cleanup is not None and today <= self._last_cleanup:
                return
            self._last_cleanup = today  # Failed cleanup also observes the daily bound.
            try:
                await self._hass.async_add_executor_job(self._cleanup, today)
            except Exception:
                _LOGGER.warning("Control Center history cleanup failed", exc_info=True)

    def _cleanup(self, today: date) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        cutoff = today - timedelta(days=6)
        for path in self._directory.glob("turns-????-??-??.jsonl"):
            try:
                day = date.fromisoformat(path.stem.removeprefix("turns-"))
            except ValueError:
                continue
            if day < cutoff:
                try:
                    path.unlink()
                except OSError:
                    _LOGGER.warning(
                        "Control Center history cleanup failed: %s",
                        path.name,
                        exc_info=True,
                    )
