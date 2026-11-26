"""Control Center observation and asynchronous history lifecycle."""

import asyncio

from homeassistant.core import HomeAssistant

from .health import ControlCenterHealth
from .models import TurnSummary
from .observer import ControlCenterObserver
from .storage import TurnHistoryStore


class ControlCenterRuntime(ControlCenterObserver):
    """Keep the observer API while publishing only frozen summaries to history."""

    def __init__(self, hass: HomeAssistant, *, entry_id: str | None = None) -> None:
        super().__init__(on_frozen=self._on_frozen)
        self.history = TurnHistoryStore(hass)
        self.health = ControlCenterHealth(hass, entry_id)
        self._hass = hass
        self._pending: set[asyncio.Task] = set()

    async def async_start(self) -> None:
        await self.history.async_start()

    def _on_frozen(self, summary: TurnSummary) -> None:
        task = self._hass.async_create_task(
            self.history.async_append(summary), "Tivoo Control Center history append"
        )
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def async_close(self) -> None:
        """Drain once the existing voice lifecycle has retired its turns."""
        await self.health.async_close()
        if self._pending:
            await asyncio.gather(*tuple(self._pending), return_exceptions=True)
