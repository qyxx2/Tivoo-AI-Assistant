"""Config flow for the MPD-Server integration."""

from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries

from .const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DOMAIN,
)


class MPDServerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure an authoritative MPD-Server HTTP endpoint."""

    VERSION = 1

    @staticmethod
    def _schema() -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(CONF_HOST, default=""): str,
                vol.Optional(CONF_PORT, default=DEFAULT_PORT): vol.Any(int, str),
                vol.Optional(CONF_NAME, default=DEFAULT_NAME): str,
            }
        )

    async def async_step_user(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Create an entry without requiring the server to be online."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input.get(CONF_HOST, "")).strip()
            raw_port = user_input.get(CONF_PORT, DEFAULT_PORT)
            name = str(user_input.get(CONF_NAME, DEFAULT_NAME)).strip() or DEFAULT_NAME

            if not host:
                errors[CONF_HOST] = "invalid_host"

            port: int | None = None
            if isinstance(raw_port, bool):
                errors[CONF_PORT] = "invalid_port"
            else:
                try:
                    port = int(raw_port)
                except (TypeError, ValueError):
                    errors[CONF_PORT] = "invalid_port"
                else:
                    if not 1 <= port <= 65535:
                        errors[CONF_PORT] = "invalid_port"

            if not errors:
                assert port is not None
                data = {
                    CONF_HOST: host,
                    CONF_PORT: port,
                    CONF_NAME: name,
                }
                return self.async_create_entry(title=name, data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=self._schema(),
            errors=errors,
        )
