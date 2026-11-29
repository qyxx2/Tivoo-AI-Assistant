"""Tests for the MPD-Server config flow."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import SOURCE_USER

from homeassistant import loader

DOMAIN = "mpd_server"


async def _start_flow(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


def _disable_runtime_setup(monkeypatch) -> None:
    import custom_components.mpd_server as integration

    async def no_setup(hass, entry):
        del hass, entry
        return True

    monkeypatch.setattr(integration, "async_setup_entry", no_setup)


async def test_manifest_and_form_expose_only_http_server_fields(
    hass, enable_custom_integrations
):
    integration = await loader.async_get_integration(hass, DOMAIN)

    assert integration.manifest["name"] == "MPD Server"
    assert integration.manifest["config_flow"] is True
    assert integration.manifest["integration_type"] == "service"

    result = await _start_flow(hass)
    assert result["type"] == "form"

    schema = result["data_schema"].schema
    fields = {marker.schema for marker in schema}
    assert fields == {"host", "port", "name"}

    defaults = {
        marker.schema: marker.default()
        for marker in schema
        if marker.default is not None
    }
    assert defaults["port"] == 8000
    assert defaults["name"] == "MPD Server"


async def test_config_flow_creates_entry_without_probing_server(
    hass, enable_custom_integrations, monkeypatch
):
    _disable_runtime_setup(monkeypatch)
    result = await _start_flow(hass)

    created = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            "host": " 2001:db8::1234 ",
            "port": 8123,
            "name": " Living Room Music ",
        },
    )

    assert created["type"] == "create_entry"
    assert created["title"] == "Living Room Music"
    assert created["data"] == {
        "host": "2001:db8::1234",
        "port": 8123,
        "name": "Living Room Music",
    }


async def test_config_flow_uses_default_name_and_port(
    hass, enable_custom_integrations, monkeypatch
):
    _disable_runtime_setup(monkeypatch)
    result = await _start_flow(hass)

    created = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"host": "mpd-server.local"},
    )

    assert created["type"] == "create_entry"
    assert created["title"] == "MPD Server"
    assert created["data"] == {
        "host": "mpd-server.local",
        "port": 8000,
        "name": "MPD Server",
    }


@pytest.mark.parametrize(
    ("user_input", "field"),
    [
        ({"host": "", "port": 8000}, "host"),
        ({"host": "   ", "port": 8000}, "host"),
        ({"host": "server", "port": False}, "port"),
        ({"host": "server", "port": 0}, "port"),
        ({"host": "server", "port": 65536}, "port"),
    ],
)
async def test_config_flow_rejects_invalid_host_or_port(
    hass, enable_custom_integrations, user_input, field
):
    result = await _start_flow(hass)

    configured = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )

    assert configured["type"] == "form"
    assert configured["errors"] == {field: f"invalid_{field}"}
