"""Read-only Control Center commands on HA's authenticated WebSocket API."""

import probatio as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from .workflow_websocket import async_register_workflow_commands

_PREFIX = "tivoo/control_center/"


def _timestamp(value: str):
    parsed = dt_util.parse_datetime(value)
    if parsed is None or parsed.utcoffset() is None:
        raise vol.Invalid("Expected an ISO-8601 timestamp with timezone")
    return parsed


def _runtime(hass, connection, msg):
    for entry in hass.data.get(DOMAIN, {}).values():
        if runtime := entry.get("control_center"):
            return runtime
    connection.send_error(msg["id"], "not_loaded", "Tivoo Control Center is not loaded")
    return None


@websocket_api.websocket_command({"type": _PREFIX + "status"})
@websocket_api.async_response
async def websocket_status(hass, connection, msg):
    """Request cached capability health and bounded recent conversation facts."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return
    health = await runtime.health.async_snapshot()
    recent = runtime.history.recent()
    latest = recent[0] if recent else None
    error = next((row for row in recent if row.status != "success"), None)
    connection.send_result(
        msg["id"],
        {
            "health": {key: item.to_dict() for key, item in health.items()},
            "recent_turn": latest.to_dict() if latest else None,
            "recent_error": error.to_dict() if error else None,
        },
    )


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "turns",
        vol.Optional("limit", default=50): vol.All(int, vol.Range(min=1, max=100)),
        vol.Optional("before"): str,
        vol.Optional("route"): vol.In(["local", "qwen", "unresolved"]),
        vol.Optional("result"): vol.In(
            ["success", "failed", "cancelled", "interrupted"]
        ),
        vol.Optional("source"): vol.In(["local", "qwen", "sherpa", "ha", "s3"]),
        vol.Optional("since"): _timestamp,
        vol.Optional("search"): str,
        vol.Optional("kind"): vol.In(["conversation", "tool", "error"]),
    }
)
@websocket_api.async_response
async def websocket_turns(hass, connection, msg):
    """Apply structured filters before returning one bounded page."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return
    rows = await runtime.history.async_query(
        **{key: value for key, value in msg.items() if key not in ("id", "type")}
    )
    connection.send_result(msg["id"], [row.to_dict() for row in rows])


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "turn",
        vol.Required("turn_id"): str,
    }
)
@websocket_api.async_response
async def websocket_turn(hass, connection, msg):
    """Read one retained frozen record."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return
    row = await runtime.history.async_get(msg["turn_id"])
    if row is None:
        connection.send_error(msg["id"], "not_found", "Turn not found")
        return
    connection.send_result(msg["id"], row.to_dict())


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "technical_logs",
        vol.Optional("source"): vol.In(
            ["tivoo", "esp32", "sherpa", "qwen", "audio", "health"]
        ),
        vol.Optional("level"): vol.In(["INFO", "WARNING", "ERROR"]),
        vol.Optional("turn_id"): str,
        vol.Optional("since"): _timestamp,
        vol.Optional("search"): str,
        vol.Optional("limit", default=100): vol.All(int, vol.Range(min=1, max=500)),
    }
)
@websocket_api.async_response
async def websocket_technical_logs(hass, connection, msg):
    """Read the small diagnostic ring without touching external logs."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return
    rows = runtime.technical_log.query(
        **{key: value for key, value in msg.items() if key not in ("id", "type")}
    )
    connection.send_result(msg["id"], [row.to_dict() for row in rows])


@websocket_api.websocket_command({"type": _PREFIX + "subscribe"})
@callback
def websocket_subscribe(hass, connection, msg):
    """Use HA unsubscribe/disconnect cleanup and release on integration unload."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return
    subscription_id = msg["id"]

    @callback
    def notify(payload):
        connection.send_event(subscription_id, payload)

    @callback
    def closed():
        connection.subscriptions.pop(subscription_id, None)

    connection.subscriptions[subscription_id] = runtime.subscribe(
        notify, on_close=closed
    )
    connection.send_result(subscription_id)


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    """Handlers resolve current runtime on demand, including after reload."""
    for handler in (
        websocket_status,
        websocket_turns,
        websocket_turn,
        websocket_technical_logs,
        websocket_subscribe,
    ):
        websocket_api.async_register_command(hass, handler)
    async_register_workflow_commands(hass)
