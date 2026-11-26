"""Control Center observation and asynchronous history lifecycle."""

import asyncio

from homeassistant.core import HomeAssistant

from .health import ControlCenterHealth
from .models import TurnSummary
from .observer import ControlCenterObserver
from .storage import TurnHistoryStore
from .technical_log import TechnicalLogBuffer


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

    def record_esp32_log(self, level: str, module: str, message: str) -> None:
        """Receive transport-validated and redacted diagnostics only."""
        self.technical_log.append("esp32", level, f"{module[:64]}: {message}")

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
