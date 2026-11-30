"""Home Assistant integration for the authoritative MPD-Server API."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import MPDServerClient
from .const import CONF_HOST, CONF_NAME, CONF_PORT, DEFAULT_NAME, DEFAULT_PORT, DOMAIN
from .coordinator import MPDServerCoordinator
from .receiver import DENON_POWER_ON_TIMEOUT_SECONDS, DenonPlaybackGuard
from .services import register_services, unregister_services

PLATFORMS = [Platform.MEDIA_PLAYER]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one MPD-Server runtime."""
    client = MPDServerClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data.get(CONF_PORT, DEFAULT_PORT),
    )
    coordinator = MPDServerCoordinator(hass, client)
    receiver_guard = DenonPlaybackGuard(
        hass,
        power_on_timeout=DENON_POWER_ON_TIMEOUT_SECONDS,
    )

    await coordinator.async_refresh()

    runtime = {
        "client": client,
        "coordinator": coordinator,
        "name": entry.data.get(CONF_NAME, DEFAULT_NAME),
        "receiver_guard": receiver_guard,
    }
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime
    await coordinator.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload one MPD-Server runtime."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False

    domain_data = hass.data.get(DOMAIN)
    if domain_data is None:
        return True

    runtime = domain_data.get(entry.entry_id)
    if runtime is not None:
        await runtime["coordinator"].async_stop()

    domain_data.pop(entry.entry_id, None)
    if not domain_data:
        unregister_services(hass)
        hass.data.pop(DOMAIN, None)
    return True
