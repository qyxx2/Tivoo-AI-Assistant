"""HA-owned panel and process-lifetime static module registration."""

from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback

PANEL_PATH = "tivoo-control-center"
_STATIC_REGISTERED = "tivoo_control_center_static_registered"


async def async_setup_panel(hass: HomeAssistant) -> None:
    """Keep static routes across reload; only the sidebar panel is removable."""
    if not hass.data.get(_STATIC_REGISTERED):
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    "/tivoo-control-center-static",
                    str(Path(__file__).parent / "frontend"),
                    False,
                )
            ]
        )
        hass.data[_STATIC_REGISTERED] = True
    if not frontend.async_panel_exists(hass, PANEL_PATH):
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_PATH,
            webcomponent_name=PANEL_PATH,
            sidebar_title="Tivoo Control Center",
            sidebar_icon="mdi:speaker",
            module_url="/tivoo-control-center-static/tivoo-control-center.js",
            config={"domain": "tivoo"},
        )


@callback
def async_unload_panel(hass: HomeAssistant) -> None:
    """Remove the panel while retaining the registered static resource."""
    frontend.async_remove_panel(hass, PANEL_PATH, warn_if_unknown=False)
