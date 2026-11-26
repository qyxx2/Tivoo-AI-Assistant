"""Control Center observation and asynchronous history lifecycle."""

import asyncio
import logging
from collections.abc import Callable

from homeassistant.core import HomeAssistant

from .health import ControlCenterHealth
from .models import TurnSummary
from .observer import ControlCenterObserver
from .storage import TurnHistoryStore
from .technical_log import TechnicalLogBuffer

_LOGGER = logging.getLogger(__name__)


class ControlCenterRuntime(ControlCenterObserver):
    """Keep the observer API while publishing only frozen summaries to history."""

    def __init__(self, hass: HomeAssistant, *, entry_id: str | None = None) -> None:
        super().__init__(on_frozen=self._on_frozen)
        self.history = TurnHistoryStore(hass)
        self.technical_log = TechnicalLogBuffer()
        self.health = ControlCenterHealth(
            hass, entry_id, technical_log=self.technical_log
        )
        self._hass = hass
        self._pending: set[asyncio.Task] = set()
        self._subscribers: dict[Callable, Callable | None] = {}

    def record_esp32_log(self, level: str, module: str, message: str) -> None:
        """Receive transport-validated and redacted diagnostics only."""
        self.technical_log.append("esp32", level, f"{module[:64]}: {message}")

    async def async_start(self) -> None:
        await self.history.async_start()

    def subscribe(
        self, handler: Callable, *, on_close: Callable | None = None
    ) -> Callable:
        """Only frozen-turn notifications; no intermediate observer events."""
        self._subscribers[handler] = on_close

        def unsubscribe() -> None:
            self._subscribers.pop(handler, None)

        return unsubscribe

    def _on_frozen(self, summary: TurnSummary) -> None:
        task = self._hass.async_create_task(
            self._async_publish(summary), "Tivoo Control Center frozen turn publication"
        )
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _async_publish(self, summary: TurnSummary) -> None:
        # Subscribers may immediately fetch details. Publish after the store has
        # updated its memory view, including when disk IO fails open.
        await self.history.async_append(summary)
        if self._subscribers:
            payload = {"turn_id": summary.turn_id}
            for handler in tuple(self._subscribers):
                try:
                    handler(payload)
                except Exception:
                    _LOGGER.warning(
                        "Control Center subscriber notification failed", exc_info=True
                    )

    async def async_close(self) -> None:
        """Drain once the existing voice lifecycle has retired its turns."""
        callbacks = tuple(self._subscribers.values())
        self._subscribers.clear()
        for on_close in callbacks:
            if on_close is not None:
                try:
                    on_close()
                except Exception:
                    _LOGGER.warning(
                        "Control Center subscription cleanup failed", exc_info=True
                    )
        await self.health.async_close()
        if self._pending:
            await asyncio.gather(*tuple(self._pending), return_exceptions=True)
