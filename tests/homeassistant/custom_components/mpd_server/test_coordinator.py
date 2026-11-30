"""Tests for MPD-Server authoritative state and realtime coordination."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from typing import Any, ClassVar

from custom_components.mpd_server.client import MPDServerError
from custom_components.mpd_server.coordinator import MPDServerCoordinator
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant.common import MockConfigEntry

DOMAIN = "mpd_server"


def _state(epoch: str, sequence: int, **extra: Any) -> dict[str, Any]:
    return {"epoch": epoch, "sequence": sequence, **extra}


def _snapshot(epoch: str, sequence: int, **extra: Any) -> dict[str, Any]:
    state = _state(epoch, sequence, **extra)
    return {
        "type": "snapshot",
        "protocol_version": 1,
        "epoch": epoch,
        "sequence": sequence,
        "state": state,
    }


def _invalidate(epoch: str, sequence: int) -> dict[str, Any]:
    return {
        "type": "invalidate",
        "protocol_version": 1,
        "epoch": epoch,
        "sequence": sequence,
        "domains": ["playback"],
        "revisions": {},
    }


@dataclass
class _Connection:
    messages: list[dict[str, Any]] = field(default_factory=list)
    error: Exception | None = None
    hold: bool = False


class FakeClient:
    def __init__(
        self,
        states: list[dict[str, Any] | Exception],
        connections: list[_Connection] | None = None,
    ) -> None:
        self._states = deque(states)
        self._last_state: dict[str, Any] | None = None
        self._connections = deque(connections or [])
        self.state_calls = 0
        self.connection_calls = 0
        self.connection_cancelled = asyncio.Event()

    async def async_get_state(self) -> dict[str, Any]:
        self.state_calls += 1
        if self._states:
            result = self._states.popleft()
            if isinstance(result, Exception):
                raise result
            self._last_state = result
        assert self._last_state is not None
        return dict(self._last_state)

    async def async_realtime_messages(self):
        self.connection_calls += 1
        connection = (
            self._connections.popleft() if self._connections else _Connection(hold=True)
        )
        if connection.error is not None:
            raise connection.error
        try:
            for message in connection.messages:
                yield dict(message)
            if connection.hold:
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.connection_cancelled.set()
            raise


async def _eventually(predicate, *, attempts: int = 100) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was not reached")


async def test_initial_refresh_saves_authoritative_snapshot(hass) -> None:
    client = FakeClient([_state("epoch-a", 4, playback={"state": "PLAYING"})])
    coordinator = MPDServerCoordinator(hass, client)

    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.snapshot == _state("epoch-a", 4, playback={"state": "PLAYING"})


async def test_initial_refresh_failure_marks_unavailable_without_raising(hass) -> None:
    client = FakeClient([MPDServerError(None, "TRANSPORT_ERROR", "server unreachable")])
    coordinator = MPDServerCoordinator(hass, client)

    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert coordinator.snapshot is None


async def test_authoritative_refresh_cannot_regress_same_epoch_sequence(hass) -> None:
    client = FakeClient(
        [
            _state("epoch-a", 5, marker="current"),
            _state("epoch-a", 4, marker="stale"),
        ]
    )
    coordinator = MPDServerCoordinator(hass, client)

    await coordinator.async_refresh()
    await coordinator.async_refresh_authoritative()

    assert coordinator.last_update_success is True
    assert coordinator.snapshot == _state("epoch-a", 5, marker="current")
    assert client.state_calls == 2


async def test_realtime_snapshot_updates_and_stale_sequence_cannot_regress(
    hass,
) -> None:
    client = FakeClient(
        [_state("epoch-a", 1)],
        [
            _Connection(
                messages=[
                    _snapshot("epoch-a", 3, marker="new"),
                    _snapshot("epoch-a", 2, marker="stale"),
                ],
                hold=True,
            )
        ],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await _eventually(lambda: coordinator.snapshot.get("sequence") == 3)

    assert coordinator.snapshot["marker"] == "new"
    await coordinator.async_stop()


async def test_contiguous_invalidates_coalesce_into_one_authoritative_refresh(
    hass,
) -> None:
    client = FakeClient(
        [
            _state("epoch-a", 1),
            _state("epoch-a", 4, marker="refreshed"),
        ],
        [
            _Connection(
                messages=[
                    _snapshot("epoch-a", 1),
                    _invalidate("epoch-a", 2),
                    _invalidate("epoch-a", 3),
                    _invalidate("epoch-a", 4),
                ],
                hold=True,
            )
        ],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await _eventually(lambda: coordinator.snapshot.get("sequence") == 4)

    assert client.state_calls == 2
    assert coordinator.snapshot["marker"] == "refreshed"
    await coordinator.async_stop()


async def test_later_invalidates_do_not_wait_for_default_ten_second_debounce(
    hass,
) -> None:
    client = FakeClient(
        [
            _state("epoch-a", 1),
            _state("epoch-a", 2, marker="first-refresh"),
            _state("epoch-a", 4, marker="coalesced-refresh"),
        ],
        [
            _Connection(
                messages=[
                    _snapshot("epoch-a", 1),
                    _invalidate("epoch-a", 2),
                    _invalidate("epoch-a", 3),
                    _invalidate("epoch-a", 4),
                ],
                hold=True,
            )
        ],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await asyncio.sleep(0.25)

    assert client.state_calls == 3
    assert coordinator.snapshot == _state("epoch-a", 4, marker="coalesced-refresh")
    await coordinator.async_stop()


async def test_unsupported_invalidate_protocol_does_not_refresh(hass) -> None:
    invalid = _invalidate("epoch-a", 2)
    invalid["protocol_version"] = 2
    client = FakeClient(
        [_state("epoch-a", 1)],
        [
            _Connection(
                messages=[_snapshot("epoch-a", 1), invalid],
                hold=True,
            )
        ],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await _eventually(lambda: client.connection_calls == 1)
    for _ in range(5):
        await asyncio.sleep(0)

    assert client.state_calls == 1
    assert coordinator.snapshot == _state("epoch-a", 1)
    await coordinator.async_stop()


async def test_old_epoch_late_snapshot_and_invalidate_are_ignored(hass) -> None:
    client = FakeClient(
        [_state("epoch-a", 5)],
        [
            _Connection(
                messages=[
                    _snapshot("epoch-b", 1, marker="epoch-b"),
                    _snapshot("epoch-a", 99, marker="late-old"),
                    _invalidate("epoch-a", 100),
                ],
                hold=True,
            )
        ],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await _eventually(lambda: coordinator.snapshot.get("epoch") == "epoch-b")
    for _ in range(5):
        await asyncio.sleep(0)

    assert coordinator.snapshot == _state("epoch-b", 1, marker="epoch-b")
    assert client.state_calls == 1
    await coordinator.async_stop()


async def test_new_epoch_invalidate_refreshes_to_full_state(hass) -> None:
    client = FakeClient(
        [_state("epoch-a", 8), _state("epoch-b", 2, marker="authoritative")],
        [
            _Connection(
                messages=[_snapshot("epoch-a", 8), _invalidate("epoch-b", 1)],
                hold=True,
            )
        ],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await _eventually(lambda: coordinator.snapshot.get("epoch") == "epoch-b")

    assert coordinator.snapshot == _state("epoch-b", 2, marker="authoritative")
    assert client.state_calls == 2
    await coordinator.async_stop()


async def test_repeated_disconnect_backoff_is_bounded_at_five_seconds(
    hass, monkeypatch
) -> None:
    sleep_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(
        "custom_components.mpd_server.coordinator._sleep_for_reconnect",
        fake_sleep,
    )
    client = FakeClient(
        [_state("epoch-a", 1)],
        [
            _Connection(error=MPDServerError(None, "TRANSPORT_ERROR", "ws down 1")),
            _Connection(error=MPDServerError(None, "TRANSPORT_ERROR", "ws down 2")),
            _Connection(error=MPDServerError(None, "TRANSPORT_ERROR", "ws down 3")),
            _Connection(error=MPDServerError(None, "TRANSPORT_ERROR", "ws down 4")),
            _Connection(hold=True),
        ],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await _eventually(lambda: len(sleep_delays) >= 4)
    await coordinator.async_stop()

    assert sleep_delays[:4] == [1, 2, 5, 5]
    assert coordinator.last_update_success is True


async def test_disconnect_uses_bounded_backoff_and_get_state_recovers_availability(
    hass, monkeypatch
) -> None:
    sleep_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(
        "custom_components.mpd_server.coordinator._sleep_for_reconnect",
        fake_sleep,
    )
    client = FakeClient(
        [
            MPDServerError(None, "TRANSPORT_ERROR", "down"),
            _state("epoch-b", 5),
            _state("epoch-b", 6),
        ],
        [
            _Connection(error=MPDServerError(None, "TRANSPORT_ERROR", "ws down")),
            _Connection(messages=[_snapshot("epoch-b", 5)], hold=True),
        ],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False

    await coordinator.async_start()
    await _eventually(lambda: client.state_calls >= 3)

    assert sleep_delays == [1]
    assert coordinator.last_update_success is True
    assert coordinator.snapshot["sequence"] == 6
    await coordinator.async_stop()


async def test_stop_cancels_open_realtime_connection_without_pending_reconnect(
    hass,
) -> None:
    client = FakeClient(
        [_state("epoch-a", 1)],
        [_Connection(hold=True)],
    )
    coordinator = MPDServerCoordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await _eventually(lambda: client.connection_calls == 1)
    await coordinator.async_stop()

    assert client.connection_cancelled.is_set()
    assert coordinator._realtime_task is None


async def test_start_registers_realtime_loop_as_background_task(
    hass, monkeypatch
) -> None:
    client = FakeClient(
        [_state("epoch-a", 1)],
        [_Connection(hold=True)],
    )
    coordinator = MPDServerCoordinator(hass, client)
    created: list[str] = []
    original = hass.async_create_background_task

    def capture_background_task(target, name: str, eager_start: bool = True):
        created.append(name)
        return original(target, name, eager_start)

    monkeypatch.setattr(hass, "async_create_background_task", capture_background_task)
    await coordinator.async_refresh()

    await coordinator.async_start()
    await _eventually(lambda: client.connection_calls == 1)

    assert created == ["mpd_server_realtime"]
    await coordinator.async_stop()


async def test_entry_loads_when_initial_state_is_unreachable_and_unloads_cleanly(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    class RuntimeClient(FakeClient):
        instances: ClassVar[list[RuntimeClient]] = []

        def __init__(self, session, host: str, port: int) -> None:
            del session
            super().__init__(
                [MPDServerError(None, "TRANSPORT_ERROR", "offline")],
                [_Connection(hold=True)],
            )
            self.host = host
            self.port = port
            self.instances.append(self)

    monkeypatch.setattr("custom_components.mpd_server.MPDServerClient", RuntimeClient)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom Music",
        data={"host": "mpd.local", "port": 8000, "name": "Bedroom Music"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED

    runtime = hass.data[DOMAIN][entry.entry_id]
    assert runtime["client"] is RuntimeClient.instances[0]
    assert runtime["name"] == "Bedroom Music"
    assert runtime["coordinator"].last_update_success is False

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.data
    assert RuntimeClient.instances[0].connection_cancelled.is_set()
