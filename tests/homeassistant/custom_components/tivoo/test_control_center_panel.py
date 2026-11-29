"""B8 real HA panel/static lifecycle, including integration reload."""

from unittest.mock import patch

from custom_components.tivoo.control_center.panel import (
    async_setup_panel,
    async_unload_panel,
)
from homeassistant.components import frontend
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry


async def test_panel_static_served_and_registration_reused(hass, hass_client):
    assert await async_setup_component(hass, "panel_custom", {})
    with patch.object(
        hass.http,
        "async_register_static_paths",
        wraps=hass.http.async_register_static_paths,
    ) as register:
        await async_setup_panel(hass)
        await async_setup_panel(hass)
        assert register.call_count == 1
        panel = hass.data[frontend.DATA_PANELS]["tivoo-control-center"]
        module_url = panel.config["_panel_custom"]["module_url"]
        assert module_url.startswith("/tivoo-control-center-static-")
        assert module_url.endswith("/tivoo-control-center.js")
        version = module_url.removeprefix("/tivoo-control-center-static-").split("/", 1)[0]
        assert version.isdigit()
        client = await hass_client()
        response = await client.get(module_url)
        assert response.status == 200
        assert 'customElements.define("tivoo-control-center"' in await response.text()
        async_unload_panel(hass)
        assert not frontend.async_panel_exists(hass, "tivoo-control-center")
        await async_setup_panel(hass)
        assert register.call_count == 1
        assert frontend.async_panel_exists(hass, "tivoo-control-center")
        async_unload_panel(hass)


async def test_integration_setup_unload_reload(hass, enable_custom_integrations):
    entry = MockConfigEntry(
        domain="tivoo",
        title="Tivoo",
        data={"media_directory": "pixelart"},
        unique_id="tivoo",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert frontend.async_panel_exists(hass, "tivoo-control-center")
    for name in ("status", "turns", "turn", "technical_logs", "subscribe"):
        assert f"tivoo/control_center/{name}" in hass.data["websocket_api"]
    runtime = hass.data["tivoo"][entry.entry_id]["control_center"]
    runtime.subscribe(lambda _: None)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not frontend.async_panel_exists(hass, "tivoo-control-center")
    assert not runtime._subscribers
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert frontend.async_panel_exists(hass, "tivoo-control-center")
    assert await hass.config_entries.async_unload(entry.entry_id)
