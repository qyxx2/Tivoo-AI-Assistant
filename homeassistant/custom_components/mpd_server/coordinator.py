"""Authoritative MPD-Server state and realtime coordination."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import MPDServerClient, MPDServerError

_LOGGER = logging.getLogger(__name__)
_RECONNECT_DELAYS = (1, 2, 5)
_INVALIDATE_REFRESH_COOLDOWN = 0.1


async def _sleep_for_reconnect(delay: float) -> None:
    await asyncio.sleep(delay)


def _valid_marker(epoch: object, sequence: object) -> tuple[str, int] | None:
    if not isinstance(epoch, str) or not epoch:
        return None
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        return None
    return epoch, sequence


class MPDServerCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Own the most recent accepted authoritative full state."""

    def __init__(self, hass: HomeAssistant, client: MPDServerClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="MPD Server",
            request_refresh_debouncer=Debouncer(
                hass,
                _LOGGER,
                cooldown=_INVALIDATE_REFRESH_COOLDOWN,
                immediate=True,
            ),
        )
        self._client = client
        self._retired_epochs: set[str] = set()
        self._invalidate_waterlines: dict[str, int] = {}
        self._realtime_task: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def snapshot(self) -> dict[str, Any] | None:
        data = self.data
        return data if isinstance(data, dict) else None

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            state = await self._client.async_get_state()
        except MPDServerError as err:
            raise UpdateFailed(err.message) from err

        accepted = self._accept_full_state(state)
        if accepted is None:
            if self.snapshot is None:
                raise UpdateFailed(
                    "MPD-Server returned an invalid or retired state snapshot"
                )
            return self.snapshot
        return accepted

    async def async_refresh_authoritative(self) -> None:
        """Refresh state without allowing stale data to regress the cache."""
        await self.async_refresh()

    async def async_start(self) -> None:
        """Start one background realtime owner."""
        if self._realtime_task is not None and not self._realtime_task.done():
            return
        self._stopping = False
        self._realtime_task = self.hass.async_create_background_task(
            self._async_realtime_loop(),
            "mpd_server_realtime",
        )

    async def async_stop(self) -> None:
        """Cancel realtime delivery and any delayed coordinator refresh."""
        self._stopping = True
        task = self._realtime_task
        self._realtime_task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self.async_shutdown()

    def _accept_full_state(self, state: object) -> dict[str, Any] | None:
        if not isinstance(state, dict):
            return None
        marker = _valid_marker(state.get("epoch"), state.get("sequence"))
        if marker is None:
            return None
        epoch, sequence = marker

        current = self.snapshot
        if current is None:
            self._invalidate_waterlines[epoch] = max(
                sequence, self._invalidate_waterlines.get(epoch, -1)
            )
            return dict(state)

        current_marker = _valid_marker(current.get("epoch"), current.get("sequence"))
        if current_marker is None:
            return dict(state)
        current_epoch, current_sequence = current_marker

        if epoch == current_epoch:
            if sequence < current_sequence:
                return None
            self._invalidate_waterlines[epoch] = max(
                sequence, self._invalidate_waterlines.get(epoch, -1)
            )
            return dict(state)

        if epoch in self._retired_epochs:
            return None

        self._retired_epochs.add(current_epoch)
        self._invalidate_waterlines[epoch] = max(
            sequence, self._invalidate_waterlines.get(epoch, -1)
        )
        return dict(state)

    async def _handle_realtime_message(self, message: object) -> None:
        if not isinstance(message, dict):
            return

        message_type = message.get("type")
        if message_type == "snapshot":
            if message.get("protocol_version") != 1:
                return
            envelope_marker = _valid_marker(
                message.get("epoch"), message.get("sequence")
            )
            state = message.get("state")
            if envelope_marker is None or not isinstance(state, dict):
                return
            state_marker = _valid_marker(state.get("epoch"), state.get("sequence"))
            if state_marker != envelope_marker:
                return
            accepted = self._accept_full_state(state)
            if accepted is not None:
                self.async_set_updated_data(accepted)
            return

        if message_type != "invalidate" or message.get("protocol_version") != 1:
            return

        marker = _valid_marker(message.get("epoch"), message.get("sequence"))
        if marker is None:
            return
        epoch, sequence = marker
        if epoch in self._retired_epochs:
            return

        current = self.snapshot
        current_marker = (
            _valid_marker(current.get("epoch"), current.get("sequence"))
            if current is not None
            else None
        )
        waterline = self._invalidate_waterlines.get(epoch, -1)
        if current_marker is not None and epoch == current_marker[0]:
            waterline = max(waterline, current_marker[1])
        if sequence <= waterline:
            return

        self._invalidate_waterlines[epoch] = sequence
        await self.async_request_refresh()

    async def _async_realtime_loop(self) -> None:
        backoff_index = 0
        reconnecting = False
        while not self._stopping:
            if reconnecting:
                await self.async_refresh_authoritative()
                if self._stopping:
                    return

            received_message = False
            try:
                async for message in self._client.async_realtime_messages():
                    if self._stopping:
                        return
                    if not received_message:
                        received_message = True
                        if reconnecting:
                            await self.async_refresh_authoritative()
                            if self._stopping:
                                return
                        backoff_index = 0
                    await self._handle_realtime_message(message)
            except asyncio.CancelledError:
                raise
            except MPDServerError as err:
                _LOGGER.debug("MPD-Server realtime disconnected: %s", err.message)
            except Exception:
                _LOGGER.exception("MPD-Server realtime loop failed")

            if self._stopping:
                return
            delay = _RECONNECT_DELAYS[min(backoff_index, len(_RECONNECT_DELAYS) - 1)]
            backoff_index = min(backoff_index + 1, len(_RECONNECT_DELAYS) - 1)
            await _sleep_for_reconnect(delay)
            reconnecting = True
