"""Small memory-only diagnostic ring; never a source of business state."""

from collections import deque
from datetime import datetime

from homeassistant.util import dt as dt_util

from .models import TechnicalLogEntry

_SOURCES = frozenset({"tivoo", "esp32", "sherpa", "qwen", "audio", "health"})
_LEVELS = frozenset({"INFO", "WARNING", "ERROR"})


class TechnicalLogBuffer:
    """Keep at most 500 short entries, newest first when queried."""

    def __init__(self, maxlen: int = 500) -> None:
        self._entries: deque[TechnicalLogEntry] = deque(maxlen=max(1, min(maxlen, 500)))

    def append(
        self,
        source: str,
        level: str,
        message: str,
        *,
        turn_id: str | None = None,
        at: datetime | None = None,
    ) -> None:
        """Ignore unsupported records; bound text without serializing or doing IO."""
        if (
            source not in _SOURCES
            or level not in _LEVELS
            or not isinstance(message, str)
        ):
            return
        self._entries.append(
            TechnicalLogEntry(
                timestamp=at if at is not None else dt_util.utcnow(),
                source=source,
                level=level,
                message=message[:512],
                turn_id=turn_id[:128] if isinstance(turn_id, str) else None,
            )
        )

    def query(
        self,
        *,
        source=None,
        level=None,
        turn_id=None,
        since=None,
        search=None,
        limit=100,
    ) -> list[TechnicalLogEntry]:
        """Filter structured fields and optionally search the short message."""
        limit = max(0, min(limit, 500))
        if limit == 0:
            return []
        needle = search.casefold() if search else None
        result = []
        for entry in reversed(self._entries):
            if (
                (source is not None and entry.source != source)
                or (level is not None and entry.level != level)
                or (turn_id is not None and entry.turn_id != turn_id)
                or (since is not None and entry.timestamp < since)
                or (needle is not None and needle not in entry.message.casefold())
            ):
                continue
            result.append(entry)
            if len(result) == limit:
                break
        return result
