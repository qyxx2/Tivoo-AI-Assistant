"""HA-owned panel and process-lifetime static module registration."""

from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback

PANEL_PATH = "tivoo-control-center"
_FRONTEND_DIR = Path(__file__).parent / "frontend"
_FRONTEND_JS = _FRONTEND_DIR / "tivoo-control-center.js"
_STATIC_REGISTERED = "tivoo_control_center_static_registered"


def _frontend_version() -> str:
    """Return a cheap version token for the shipped frontend asset."""
    return str(_FRONTEND_JS.stat().st_mtime_ns)


def _static_url(version: str) -> str:
    return f"/tivoo-control-center-static-{version}"


def _module_url(version: str) -> str:
    return f"{_static_url(version)}/tivoo-control-center.js"


async def async_setup_panel(hass: HomeAssistant) -> None:
    """Keep versioned static routes across reload; only the panel is removable."""
    version = _frontend_version()
    registered = hass.data.setdefault(_STATIC_REGISTERED, set())
    if version not in registered:
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    _static_url(version),
                    str(_FRONTEND_DIR),
                    False,
                )
            ]
        )
        registered.add(version)
    if not frontend.async_panel_exists(hass, PANEL_PATH):
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_PATH,
            webcomponent_name=PANEL_PATH,
            sidebar_title="Tivoo Control Center",
            sidebar_icon="mdi:speaker",
            module_url=_module_url(version),
            config={"domain": "tivoo"},
        )


@callback
def async_unload_panel(hass: HomeAssistant) -> None:
    """Remove the panel while retaining the registered static resource."""
    frontend.async_remove_panel(hass, PANEL_PATH, warn_if_unknown=False)
