"""Process-local endpoint objects, separate from authoritative definitions."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True)
class EndpointRecordV1:
    endpoint_id: str
    display_name: str
    registered_at: datetime
    qwen_bridge: Any = field(repr=False, compare=False)
    adapter: Any = field(repr=False, compare=False)
    available: bool = False
    qwen_ready: bool = False
    output_owner_state: str = "unavailable"
    last_active_at: datetime | None = None


class EndpointRegistry:
    """Keep only live endpoint mappings; no persistence or speech ownership.

    Availability reflects the current transport control channel. B19 will own
    Qwen qualification, owner arbitration, activity and target resolution.
    """

    def __init__(self) -> None:
        self._endpoints: dict[str, EndpointRecordV1] = {}

    def register(
        self, entry_id: str, qwen_bridge: Any, adapter: Any, display_name: str
    ) -> None:
        self._endpoints[entry_id] = EndpointRecordV1(
            endpoint_id=entry_id,
            display_name=display_name,
            registered_at=datetime.now(UTC),
            qwen_bridge=qwen_bridge,
            adapter=adapter,
        )

    def unregister(self, entry_id: str) -> None:
        self._endpoints.pop(entry_id, None)

    def get(self, entry_id: str) -> EndpointRecordV1 | None:
        record = self._endpoints.get(entry_id)
        if record is None:
            return None
        return replace(
            record, available=record.adapter.states.get("control") == "connected"
        )

    def clear(self) -> None:
        self._endpoints.clear()
